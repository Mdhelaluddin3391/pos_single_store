import uuid
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum, Count, Q, Value, DecimalField, Exists, OuterRef, Subquery
from django.db.models.functions import Coalesce, Abs
from django.utils import timezone
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response

from orders.models import OrderItem
from catalog.models import Product, StoreProduct
from inventory.models import Inventory, InventoryBatch, InboundLog, StockMovement
from warehouse.models import Store, Bin, Zone, Rack, Shelf
from core.admin_serializers import (
    AdminInboundLogSerializer,
    AdminInventorySerializer,
    AdminStockMovementSerializer,
    AdminStoreProductSerializer,
)
from core.permissions import (
    IsSuperAdminOrAdmin,
    IsStaffOrAdmin,
    IsManagerOrAdmin,
    IsEmployeeOrManager,
    IsInventoryOrAdmin,
    IsAccountantOrAdmin,
    IsCentralCatalogWriteOrReadOnly,
)
from core.utils.dates import parse_indian_date
from core.utils.numbers import safe_decimal
from core.utils.stores import (
    resolve_authorized_store_id,
    resolve_request_store,
    user_can_access_store,
    get_user_allowed_store_ids,
    is_global_admin,
)


class AdminBinViewSet(viewsets.ModelViewSet):
    permission_classes = [IsInventoryOrAdmin]
    queryset = Bin.objects.all().select_related('shelf__rack__zone__store').order_by(
        'shelf__rack__zone__code', 'shelf__rack__rack_number', 'shelf__shelf_code', 'bin_number'
    )

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsStaffOrAdmin()]
        return [IsInventoryOrAdmin()]

    def get_serializer_class(self):
        from rest_framework import serializers

        class _AdminBinSerializer(serializers.ModelSerializer):
            store = serializers.IntegerField(source='shelf.rack.zone.store_id', read_only=True)
            store_name = serializers.CharField(source='shelf.rack.zone.store.name', read_only=True)
            aisle = serializers.CharField(source='shelf.rack.zone.code', read_only=True)
            zone = serializers.CharField(source='shelf.rack.zone.name', read_only=True)
            rack = serializers.CharField(source='shelf.rack.rack_number', read_only=True)
            shelf = serializers.CharField(source='shelf.shelf_code', read_only=True)
            bin = serializers.CharField(source='bin_number', read_only=True)
            skus_count = serializers.IntegerField(read_only=True, default=0)
            total_units = serializers.FloatField(read_only=True, default=0.0)
            quarantined_units = serializers.FloatField(read_only=True, default=0.0)
            is_damaged = serializers.SerializerMethodField()

            def get_is_damaged(self, obj):
                return (obj.shelf.rack.zone.code or '').upper() == 'DMG'

            class Meta:
                model = Bin
                fields = [
                    'id', 'store', 'store_name', 'aisle', 'zone', 'rack', 'shelf', 'bin',
                    'barcode', 'skus_count', 'total_units', 'quarantined_units', 'is_damaged',
                ]

        return _AdminBinSerializer

    @staticmethod
    def _parse_location_hierarchy(store, data, fallback_bin=None):
        import re
        default_aisle = fallback_bin.shelf.rack.zone.code if fallback_bin else 'A'
        default_rack = str(fallback_bin.shelf.rack.rack_number) if fallback_bin else '1'
        default_shelf = fallback_bin.shelf.shelf_code if fallback_bin else 'A'
        default_bin = str(fallback_bin.bin_number) if fallback_bin else '1'

        raw_aisle = str(data.get('aisle') or data.get('zone_code') or data.get('zone') or default_aisle).upper().strip()
        aisle = re.sub(r'[^A-Z0-9_-]', '', raw_aisle)[:20]
        if not aisle:
            raise ValueError('Aisle / zone code is required (letters or digits).')

        raw_zone_name = str(data.get('zone_name') or '').strip()
        rack_str = str(data.get('rack') or default_rack).strip()
        raw_shelf = str(data.get('shelf') or default_shelf).upper().strip()
        bin_str = str(data.get('bin') or default_bin).strip()

        rack_digits = re.sub(r'\D', '', rack_str)
        bin_digits = re.sub(r'\D', '', bin_str)
        rack_num = int(rack_digits) if rack_digits else 1
        bin_num = int(bin_digits) if bin_digits else 1
        if rack_num < 1 or bin_num < 1:
            raise ValueError('Rack number and Bin number must be positive integers.')

        s_code = re.sub(r'[^A-Z0-9]', '', raw_shelf)[:10]
        if not s_code:
            raise ValueError('Shelf code is required (e.g. A, B, 1).')

        zone_defaults = {'name': raw_zone_name or (f"Damaged Quarantine" if aisle == 'DMG' else f"Aisle {aisle}")}
        zone, created_zone = Zone.objects.get_or_create(store=store, code=aisle, defaults=zone_defaults)
        if not created_zone and raw_zone_name and zone.name != raw_zone_name:
            zone.name = raw_zone_name
            zone.save(update_fields=['name'])

        rack, _ = Rack.objects.get_or_create(zone=zone, rack_number=rack_num)
        shelf, _ = Shelf.objects.get_or_create(rack=rack, shelf_code=s_code, defaults={'level': 1})
        return shelf, bin_num

    def _annotated_qs(self, qs):
        from decimal import Decimal
        from django.db.models import DecimalField, Value
        from django.db.models.functions import Coalesce
        return qs.annotate(
            skus_count=Count(
                'inventory__product',
                filter=Q(inventory__on_hand__gt=0) | Q(inventory__quarantined__gt=0),
                distinct=True,
            ),
            total_units=Coalesce(
                Sum('inventory__on_hand', filter=Q(inventory__on_hand__gt=0)),
                Value(Decimal('0.000'), output_field=DecimalField(max_digits=14, decimal_places=3)),
            ),
            quarantined_units=Coalesce(
                Sum('inventory__quarantined', filter=Q(inventory__quarantined__gt=0)),
                Value(Decimal('0.000'), output_field=DecimalField(max_digits=14, decimal_places=3)),
            ),
        )

    def create(self, request, *args, **kwargs):
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({"error": "Invalid store"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            shelf, bin_num = self._parse_location_hierarchy(store, request.data)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        bin_obj, created = Bin.objects.get_or_create(shelf=shelf, bin_number=bin_num)
        annotated = self._annotated_qs(Bin.objects.select_related('shelf__rack__zone__store').filter(pk=bin_obj.pk)).first()
        serializer = self.get_serializer(annotated)
        data = dict(serializer.data)
        data['already_existed'] = not created
        return Response(data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    def update(self, request, *args, **kwargs):
        bin_obj = self.get_object()
        current_store = bin_obj.shelf.rack.zone.store
        if not user_can_access_store(request.user, current_store.id):
            return Response({"error": "Unauthorized store access."}, status=status.HTTP_403_FORBIDDEN)
        raw_sid = request.data.get('store') or request.data.get('store_id') or current_store.id
        sid, err = resolve_authorized_store_id(request, raw_store_id=raw_sid)
        if err:
            return err
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({"error": "Invalid store"}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            try:
                shelf, bin_num = self._parse_location_hierarchy(store, request.data, fallback_bin=bin_obj)
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            conflict = Bin.objects.filter(shelf=shelf, bin_number=bin_num).exclude(pk=bin_obj.pk).first()
            if conflict:
                return Response(
                    {"error": f"Bin {conflict.barcode} already exists in this store."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            bin_obj.shelf = shelf
            bin_obj.bin_number = bin_num
            bin_obj.save(update_fields=['shelf', 'bin_number'])

        annotated = self._annotated_qs(Bin.objects.select_related('shelf__rack__zone__store').filter(pk=bin_obj.pk)).first()
        serializer = self.get_serializer(annotated)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def partial_update(self, request, *args, **kwargs):
        return self.update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        bin_obj = self.get_object()
        current_store = bin_obj.shelf.rack.zone.store
        if not user_can_access_store(request.user, current_store.id):
            return Response({"error": "Unauthorized store access."}, status=status.HTTP_403_FORBIDDEN)
        live_stock = Inventory.objects.filter(bin=bin_obj).filter(
            Q(on_hand__gt=0) | Q(reserved__gt=0) | Q(quarantined__gt=0)
        )
        if live_stock.exists():
            sku_cnt = live_stock.values('product_id').distinct().count()
            unit_sum = live_stock.aggregate(
                total=Sum('on_hand'), q_total=Sum('quarantined')
            )
            total_u = float((unit_sum['total'] or 0) + (unit_sum['q_total'] or 0))
            return Response(
                {
                    "error": f"Cannot delete bin {bin_obj.barcode} — it holds {total_u:g} unit(s) across {sku_cnt} SKU(s). Move stock first.",
                    "skus_count": sku_cnt,
                    "total_units": total_u,
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['get'], url_path='contents', permission_classes=[IsStaffOrAdmin])
    def contents(self, request, pk=None):
        bin_obj = self.get_object()
        inv_qs = (
            Inventory.objects.filter(bin=bin_obj)
            .filter(Q(on_hand__gt=0) | Q(reserved__gt=0) | Q(quarantined__gt=0))
            .select_related('product', 'batch', 'vendor')
            .order_by('product__name')
        )
        items = []
        for row in inv_qs:
            p = row.product
            b = row.batch
            items.append({
                'inventory_id': row.id,
                'product_id': p.id,
                'name': p.name,
                'barcode': p.barcode or p.sku or '',
                'sku': p.sku or '',
                'unit': p.unit or 'pcs',
                'batch_number': b.batch_number if b else '',
                'expiry_date': b.expiry_date.isoformat() if (b and b.expiry_date) else None,
                'mrp': float(b.mrp) if (b and b.mrp is not None) else (float(p.mrp) if p.mrp is not None else 0),
                'vendor_name': row.vendor.name if row.vendor else 'Store Owned',
                'on_hand': float(row.on_hand or 0),
                'reserved': float(row.reserved or 0),
                'quarantined': float(row.quarantined or 0),
            })
        return Response({
            'bin_id': bin_obj.id,
            'barcode': bin_obj.barcode,
            'zone': bin_obj.shelf.rack.zone.name,
            'aisle': bin_obj.shelf.rack.zone.code,
            'rack': str(bin_obj.shelf.rack.rack_number),
            'shelf': bin_obj.shelf.shelf_code,
            'bin': str(bin_obj.bin_number),
            'total_skus': len({i['product_id'] for i in items}),
            'total_units': sum(i['on_hand'] + i['quarantined'] for i in items),
            'items': items,
        })

    @action(detail=False, methods=['post'], url_path='bulk-create', permission_classes=[IsInventoryOrAdmin])
    def bulk_create(self, request):
        import re
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({"error": "Invalid store"}, status=status.HTTP_400_BAD_REQUEST)

        raw_aisles = str(request.data.get('aisles') or request.data.get('aisle') or '').upper()
        aisles = [re.sub(r'[^A-Z0-9_-]', '', a.strip())[:20] for a in raw_aisles.split(',')]
        aisles = [a for a in aisles if a]
        if not aisles:
            return Response({"error": "Enter at least one aisle/zone code (e.g. A, B, C)."}, status=status.HTTP_400_BAD_REQUEST)

        zone_name_input = str(request.data.get('zone_name') or '').strip()
        try:
            rack_from = int(request.data.get('rack_from') or 1)
            rack_to = int(request.data.get('rack_to') or request.data.get('racks') or 1)
            shelves_count = int(request.data.get('shelves_count') or request.data.get('shelves') or 1)
            bins_per_shelf = int(request.data.get('bins_per_shelf') or request.data.get('bins') or 1)
        except (TypeError, ValueError):
            return Response({"error": "Rack, shelf, and bin values must be whole numbers."}, status=status.HTTP_400_BAD_REQUEST)

        if rack_from < 1 or rack_to < rack_from or rack_to > 999:
            return Response({"error": "Rack range must be valid (e.g. 1 to 10)."}, status=status.HTTP_400_BAD_REQUEST)
        if shelves_count < 1 or shelves_count > 26:
            return Response({"error": "Shelves per rack must be between 1 and 26."}, status=status.HTTP_400_BAD_REQUEST)
        if bins_per_shelf < 1 or bins_per_shelf > 50:
            return Response({"error": "Bins per shelf must be between 1 and 50."}, status=status.HTTP_400_BAD_REQUEST)

        planned = len(aisles) * (rack_to - rack_from + 1) * shelves_count * bins_per_shelf
        if planned > 500:
            return Response(
                {"error": f"This would generate {planned} bins at once (max 500 per batch). Narrow the range."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        shelf_letters = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
        created_count = 0
        skipped_count = 0
        with transaction.atomic():
            for aisle_code in aisles:
                z_name = zone_name_input if (zone_name_input and len(aisles) == 1) else (
                    'Damaged Quarantine' if aisle_code == 'DMG' else f'Aisle {aisle_code}'
                )
                zone, _ = Zone.objects.get_or_create(store=store, code=aisle_code, defaults={'name': z_name})
                for r_num in range(rack_from, rack_to + 1):
                    rack, _ = Rack.objects.get_or_create(zone=zone, rack_number=r_num)
                    for s_idx in range(shelves_count):
                        s_code = shelf_letters[s_idx]
                        shelf, _ = Shelf.objects.get_or_create(rack=rack, shelf_code=s_code, defaults={'level': s_idx + 1})
                        for b_num in range(1, bins_per_shelf + 1):
                            _, was_created = Bin.objects.get_or_create(shelf=shelf, bin_number=b_num)
                            if was_created:
                                created_count += 1
                            else:
                                skipped_count += 1

        return Response({
            'success': True,
            'created': created_count,
            'skipped': skipped_count,
            'total_planned': planned,
            'message': f'{created_count} bin(s) created' + (f', {skipped_count} already existed.' if skipped_count else '.'),
        }, status=status.HTTP_201_CREATED)

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = super().get_queryset()
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(shelf__rack__zone__store_id=sid)
        return self._annotated_qs(qs)


def _resolve_bin_from_barcode(store, bin_barcode):
    return Bin.resolve_from_barcode(store, bin_barcode)


class AdminInventoryViewSet(viewsets.ModelViewSet):
    permission_classes = [IsInventoryOrAdmin]
    serializer_class = AdminInventorySerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = Inventory.objects.all().select_related('product', 'store', 'bin', 'batch', 'vendor').order_by('-id')
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(store_id=sid)

        vendor_id = self.request.query_params.get('vendor_id') or self.request.query_params.get('vendor')
        if vendor_id:
            v_str = str(vendor_id).strip().lower()
            if v_str in ['self', 'store', 'store_own', 'none', 'null', '0']:
                qs = qs.filter(vendor__isnull=True)
            elif v_str.isdigit():
                qs = qs.filter(vendor_id=int(v_str))
        return qs


class AdminStoreProductViewSet(viewsets.ModelViewSet):
    permission_classes = [IsEmployeeOrManager]
    serializer_class = AdminStoreProductSerializer

    def get_permissions(self):
        if self.action == 'destroy':
            return [IsSuperAdminOrAdmin()]
        if self.action == 'asset_valuation':
            return [IsAccountantOrAdmin()]
        if self.request.method in SAFE_METHODS:
            return [IsStaffOrAdmin()]
        return [IsCentralCatalogWriteOrReadOnly()]

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from inventory.models import Inventory
        sid, err = resolve_authorized_store_id(self.request)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first() if sid else None

        qs = StoreProduct.objects.all().select_related(
            'product', 'product__category', 'product__parent_product', 'product__brand', 'store'
        ).order_by('-id')
        barcode = self.request.query_params.get('barcode') or self.request.query_params.get('sku')
        search = self.request.query_params.get('search') or self.request.query_params.get('q')
        include_uninbounded = self.request.query_params.get('include_uninbounded', 'false').lower() in ['true', '1']
        vendor_id = self.request.query_params.get('vendor_id') or self.request.query_params.get('vendor')
        
        if store:
            qs = qs.filter(store=store)

        if vendor_id:
            v_str = str(vendor_id).strip().lower()
            if v_str in ['self', 'store', 'store_own', 'none', 'null', '0']:
                qs = qs.filter(
                    Exists(Inventory.objects.filter(
                        Q(product=OuterRef('product')) | Q(product=OuterRef('product__parent_product')),
                        store=OuterRef('store'),
                        vendor__isnull=True,
                        on_hand__gt=0
                    ))
                )
            elif v_str.isdigit():
                qs = qs.filter(
                    Exists(Inventory.objects.filter(
                        Q(product=OuterRef('product')) | Q(product=OuterRef('product__parent_product')),
                        store=OuterRef('store'),
                        vendor_id=int(v_str),
                        on_hand__gt=0
                    ))
                )

        if getattr(self, 'action', None) == 'list' and not include_uninbounded and not barcode and not search and not vendor_id:
            # Strictly show ONLY products that have active physical inventory placed in shelf bins in this store
            inv_sub = Inventory.objects.filter(
                Q(product=OuterRef('product')) | Q(product=OuterRef('product__parent_product')),
                store=OuterRef('store'),
                on_hand__gt=0,
                bin__isnull=False
            )
            qs = qs.filter(Exists(inv_sub))
            
        if barcode:
            from catalog.barcode_services import normalize_barcode, get_barcode_candidates
            clean_b = normalize_barcode(barcode)
            cands = get_barcode_candidates(clean_b) if clean_b else [barcode]
            barcode_qs = qs.filter(Q(product__barcode__in=cands) | Q(product__sku__in=cands) | Q(product__barcode__icontains=clean_b) | Q(product__sku__icontains=clean_b))
            
            # Auto-synthesize StoreProduct if product exists in master catalog
            if not barcode_qs.exists():
                from catalog.barcode_services import find_product_by_barcode
                found_prod = find_product_by_barcode(barcode)
                if found_prod and store:
                    sp, _ = StoreProduct.objects.get_or_create(
                        store=store,
                        product=found_prod,
                        defaults={
                            'price': found_prod.mrp,
                            'is_active': bool(found_prod.sku_status == 'LIVE' and found_prod.is_active),
                        }
                    )
                    return StoreProduct.objects.filter(id=sp.id).select_related('product', 'store')
            return barcode_qs
            
        stock_status = self.request.query_params.get('stock_status')
        if stock_status and store:
            inv_sum = Inventory.objects.filter(
                store=store,
                product=OuterRef('product')
            ).values('product').annotate(total=Sum('on_hand')).values('total')
            qs = qs.annotate(stock_qty=Coalesce(Subquery(inv_sum[:1]), Value(0, output_field=DecimalField())))
            st_up = stock_status.strip().upper()
            if st_up == 'OOS':
                qs = qs.filter(stock_qty__lte=0)
            elif st_up == 'LOW':
                qs = qs.filter(stock_qty__gt=0, stock_qty__lt=10)
            elif st_up == 'IN':
                qs = qs.filter(stock_qty__gte=10)

        if search:
            s = search.strip()
            qs = qs.filter(Q(product__name__icontains=s) | Q(product__barcode__icontains=s) | Q(product__sku__icontains=s) | Q(product__brand__name__icontains=s))
            
        return qs

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """
        Ultra-fast O(1) SQL aggregation for Store App Inventory summary badges.
        Returns total, oos, low, and in_stock counts without serializing hundreds of products.
        """
        from core.utils.stores import resolve_request_store
        store = resolve_request_store(request)
        if not store:
            return Response({'total': 0, 'oos': 0, 'low': 0, 'in_stock': 0})
        
        inv_sum = Inventory.objects.filter(
            store=store,
            product=OuterRef('product')
        ).values('product').annotate(total=Sum('on_hand')).values('total')

        qs = StoreProduct.objects.filter(store=store).annotate(
            stock_qty=Coalesce(Subquery(inv_sum[:1]), Value(0, output_field=DecimalField()))
        )

        stats = qs.aggregate(
            total=Count('id'),
            oos=Count('id', filter=Q(stock_qty__lte=0)),
            low=Count('id', filter=Q(stock_qty__gt=0, stock_qty__lt=10)),
            in_stock=Count('id', filter=Q(stock_qty__gte=10)),
        )
        return Response({
            'total': stats['total'] or 0,
            'oos': stats['oos'] or 0,
            'low': stats['low'] or 0,
            'in_stock': stats['in_stock'] or 0,
        })

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        from core.utils.stores import resolve_request_store
        store = resolve_request_store(request)
        
        limit_param = request.query_params.get('limit')
        if limit_param and limit_param.isdigit():
            queryset = queryset[:int(limit_param)]

        # Opt-in pagination only when page or page_size is explicitly passed
        # (preserves legacy array responses for InventoryPage, RecommendationsPage, and store_app_mobile)
        wants_pagination = (
            'page' in request.query_params or 'page_size' in request.query_params
        ) and request.query_params.get('paginate') != 'false'

        paginator = None
        if wants_pagination:
            from exidash_backend.pagination import AdminPagination
            paginator = AdminPagination()
            page = paginator.paginate_queryset(queryset, request, view=self)
        else:
            page = self.paginate_queryset(queryset)
        items = list(page) if page is not None else list(queryset)
        
        from core.utils.inventory_preloader import build_preloaded_inventory_map
        preloaded = build_preloaded_inventory_map(items, store)
        
        serializer = self.get_serializer(
            items,
            many=True,
            context={**self.get_serializer_context(), 'preloaded_inventory': preloaded}
        )
        if page is not None:
            if paginator is not None:
                return paginator.get_paginated_response(serializer.data)
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def get_object(self):
        try:
            return super().get_object()
        except Exception:
            if str(self.request.query_params.get('by_product', '')).lower() in ('true', '1'):
                pk = self.kwargs.get('pk')
                from core.utils.stores import resolve_request_store
                store = resolve_request_store(self.request)
                if store and pk:
                    sp = StoreProduct.objects.filter(store=store, product_id=pk).first()
                    if sp:
                        return sp
            raise

    @transaction.atomic
    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        req_store = serializer.validated_data.get('store')
        if req_store and not user_can_access_store(self.request.user, req_store.id):
            raise PermissionDenied('Unauthorized to create StoreProduct for another store.')
        from core.utils.stores import tenant_has_mega_store
        if (
            req_store
            and getattr(req_store, 'store_type', '') != 'MEGA_STORE'
            and not is_global_admin(self.request.user)
            and tenant_has_mega_store(req_store.tenant_id)
        ):
            # Non-admin staff on Dark/Super store cannot set custom selling price below/above MRP directly
            if 'price' in self.request.data or 'discount' in self.request.data:
                raise PermissionDenied('Only Admin / CEO or Mega Store setup can configure selling prices and offers.')
        instance = serializer.save()
        
        from decimal import Decimal
        on_hand_val = Decimal('0.000')
        if 'on_hand' in self.request.data:
            try:
                on_hand_val = max(Decimal('0.000'), Decimal(str(self.request.data['on_hand'])))
            except (ValueError, TypeError):
                on_hand_val = Decimal('0.000')
                
        bin_barcode = self.request.data.get('bin_barcode')
        bin_obj = _resolve_bin_from_barcode(instance.store, bin_barcode)
        if on_hand_val > 0 and not bin_obj:
            if not getattr(instance.store, 'bin_tracking_enabled', True):
                from inventory.services import get_or_create_default_floor_bin
                bin_obj = get_or_create_default_floor_bin(instance.store)
            else:
                from rest_framework.exceptions import ValidationError
                raise ValidationError({'bin_barcode': 'Valid Bin Location is strictly required when receiving or adding physical stock.'})
        
        expiry_date = self.request.data.get('expiry_date')
        manufacture_date = self.request.data.get('manufacture_date')
        shelf_life_value = self.request.data.get('shelf_life_value')
        shelf_life_unit = self.request.data.get('shelf_life_unit')
        
        from core.utils.dates import parse_indian_date
        if manufacture_date and str(manufacture_date).strip():
            mfg_date_obj = parse_indian_date(manufacture_date)
            manufacture_date = str(mfg_date_obj) if mfg_date_obj else None
        else:
            manufacture_date = None

        if expiry_date and str(expiry_date).strip():
            exp_date_obj = parse_indian_date(expiry_date)
            expiry_date = str(exp_date_obj) if exp_date_obj else None

        if (not expiry_date or not str(expiry_date).strip()) and manufacture_date:
            shelf_val = shelf_life_value or instance.product.shelf_life_value
            shelf_unit = shelf_life_unit or instance.product.shelf_life_unit or 'months'
            if shelf_val:
                from inventory.services import calculate_expiry_from_mfg
                calc_exp = calculate_expiry_from_mfg(manufacture_date, shelf_val, shelf_unit)
                if calc_exp:
                    expiry_date = str(calc_exp)

        if expiry_date and not str(expiry_date).strip():
            expiry_date = None
        if isinstance(expiry_date, str):
            expiry_date = parse_indian_date(expiry_date.strip())
        if isinstance(manufacture_date, str):
            manufacture_date = parse_indian_date(manufacture_date.strip())
            
        try:
            purchase_price = float(self.request.data.get('purchase_price') or 0.0)
        except (ValueError, TypeError):
            purchase_price = 0.0
            
        raw_batch_number = (self.request.data.get('batch_number') or '').strip()
        batch_number = raw_batch_number
        if not batch_number:
            # Use SKU as primary identifier (SKU defaults to barcode if not set)
            batch_number = f"{instance.product.sku or instance.product.barcode}-B{timezone.now().strftime('%Y%m%d%H%M%S')}"
            
        target_prod = instance.product.parent_product if instance.product.parent_product else instance.product

        # Create inventory batch if expiry date, purchase price, or initial on_hand provided
        batch = None
        if expiry_date or manufacture_date or purchase_price > 0 or on_hand_val > 0:
            existing_batch = InventoryBatch.objects.filter(batch_number=batch_number).first()
            if existing_batch:
                if existing_batch.product_id == target_prod.id:
                    batch = existing_batch
                elif raw_batch_number:
                    from rest_framework.exceptions import ValidationError
                    raise ValidationError({'batch_number': f'Batch number "{batch_number}" already exists for another product.'})
                else:
                    batch_number = f"{batch_number}-{uuid.uuid4().hex[:4]}"
            if not batch:
                batch = InventoryBatch.objects.create(
                    product=target_prod,
                    batch_number=batch_number,
                    manufacture_date=manufacture_date,
                    expiry_date=expiry_date,
                    purchase_price=purchase_price,
                    mrp=target_prod.mrp or Decimal('0.00')
                )
            
        inv = Inventory.objects.filter(
            product=target_prod,
            store=instance.store,
            bin=bin_obj,
            batch=batch
        ).first()
        if inv:
            inv.on_hand += on_hand_val
            inv.save(update_fields=['on_hand'])
        else:
            inv = Inventory.objects.create(
                product=target_prod,
                store=instance.store,
                on_hand=on_hand_val,
                reserved=0,
                bin=bin_obj,
                batch=batch
            )
        
        if expiry_date:
            instance.expiry_date = expiry_date
            instance.save(update_fields=['expiry_date'])
        
        if on_hand_val > 0:
            StockMovement.objects.create(
                inventory=inv,
                movement_type='INBOUND',
                quantity=on_hand_val,
                reference_id='INITIAL_ONBOARD',
                performed_by=self.request.user
            )

    def partial_update(self, request, *args, **kwargs):
        with transaction.atomic():
            instance = self.get_object()
            if not user_can_access_store(request.user, instance.store_id):
                return Response({'error': 'Unauthorized for this store.'}, status=status.HTTP_403_FORBIDDEN)

            # Enforce strict selling price governance (ADMIN/CEO always; MANAGER on standalone/MEGA_STORE; NEVER employee/cashier/etc.)
            from core.permissions import can_user_edit_selling_price
            if not can_user_edit_selling_price(request.user, store=instance.store):
                if 'price' in request.data or 'discount' in request.data:
                    req_price = request.data.get('price')
                    req_discount = request.data.get('discount')
                    price_changed = req_price is not None and str(req_price).strip() != '' and safe_decimal(req_price) != instance.price
                    discount_changed = req_discount is not None and str(req_discount) != str(instance.discount or '')
                    if price_changed or discount_changed:
                        return Response(
                            {'error': 'Only Admin, CEO, or authorized Store Manager can change selling price or discount.'},
                            status=status.HTTP_403_FORBIDDEN
                        )

            target_prod = instance.product.parent_product if getattr(instance.product, 'parent_product_id', None) else instance.product

            # 1. Update expiry date if provided (scoped ONLY to this store's inventory batch when batch_id specified)
            if 'expiry_date' in request.data:
                from core.utils.dates import parse_indian_date
                raw_exp = request.data.get('expiry_date')
                new_exp = parse_indian_date(raw_exp) if raw_exp else None
                instance.expiry_date = new_exp
                instance.save(update_fields=['expiry_date'])

                batch_id = request.data.get('batch_id')
                if batch_id and Inventory.objects.filter(store=instance.store, product=target_prod, batch_id=batch_id).exists():
                    InventoryBatch.objects.filter(id=batch_id, product=target_prod).update(expiry_date=new_exp)

            # 2. Update stock if on_hand is passed
            if 'on_hand' in request.data:
                try:
                    from decimal import Decimal
                    new_on_hand = max(Decimal('0.000'), Decimal(str(request.data['on_hand'])))
                except (ValueError, TypeError):
                    new_on_hand = Decimal('0.000')

                inventory_id = request.data.get('inventory_id')
                bin_barcode = request.data.get('bin_barcode')

                inv = None
                if inventory_id:
                    inv = Inventory.objects.filter(id=inventory_id, store=instance.store, product=target_prod).first()
                elif bin_barcode:
                    bin_obj = _resolve_bin_from_barcode(instance.store, bin_barcode)
                    inv = Inventory.objects.filter(store=instance.store, product=target_prod, bin=bin_obj).first()

                if inv:
                    diff = new_on_hand - inv.on_hand
                    if diff != 0:
                        inv.on_hand = new_on_hand
                        inv.save()
                        StockMovement.objects.create(
                            inventory=inv,
                            movement_type='ADJUSTMENT',
                            quantity=diff,
                            reference_id='MANUAL_ADJUST',
                            performed_by=request.user
                        )
                else:
                    inv_qs = Inventory.objects.filter(product=target_prod, store=instance.store)
                    count = inv_qs.count()
                    if count == 0:
                        bin_obj = _resolve_bin_from_barcode(instance.store, bin_barcode)
                        if not bin_obj:
                            bin_obj = Bin.objects.filter(shelf__rack__zone__store=instance.store).first()
                        new_inv = Inventory.objects.create(
                            product=target_prod,
                            store=instance.store,
                            bin=bin_obj,
                            on_hand=new_on_hand,
                            reserved=0
                        )
                        if new_on_hand > 0:
                            StockMovement.objects.create(
                                inventory=new_inv,
                                movement_type='ADJUSTMENT',
                                quantity=new_on_hand,
                                reference_id='MANUAL_ADJUST',
                                performed_by=request.user
                            )
                    elif count == 1:
                        single_inv = inv_qs.first()
                        diff = new_on_hand - single_inv.on_hand
                        if diff != 0:
                            single_inv.on_hand = new_on_hand
                            single_inv.save()
                            StockMovement.objects.create(
                                inventory=single_inv,
                                movement_type='ADJUSTMENT',
                                quantity=diff,
                                reference_id='MANUAL_ADJUST',
                                performed_by=request.user
                            )
                    else:
                        current_total = inv_qs.aggregate(total=Sum('on_hand'))['total'] or 0
                        diff = new_on_hand - current_total
                        if diff > 0:
                            primary_inv = inv_qs.first()
                            primary_inv.on_hand += diff
                            primary_inv.save()
                            StockMovement.objects.create(
                                inventory=primary_inv,
                                movement_type='ADJUSTMENT',
                                quantity=diff,
                                reference_id='MANUAL_ADJUST',
                                performed_by=request.user
                            )
                        elif diff < 0:
                            remaining_deduct = abs(diff)
                            for bin_inv in inv_qs.order_by('-on_hand'):
                                deduct = min(bin_inv.on_hand, remaining_deduct)
                                if deduct > 0:
                                    bin_inv.on_hand -= deduct
                                    bin_inv.save()
                                    remaining_deduct -= deduct
                                    StockMovement.objects.create(
                                        inventory=bin_inv,
                                        movement_type='ADJUSTMENT',
                                        quantity=-deduct,
                                        reference_id='MANUAL_ADJUST',
                                        performed_by=request.user
                                    )
                                if remaining_deduct <= 0:
                                    break

            resp = super().partial_update(request, *args, **kwargs)
            if 'price' in request.data:
                instance.refresh_from_db()
                if getattr(instance.product, 'is_loose_item', False) or instance.product.variants.exists():
                    from catalog.pricing_services import propagate_parent_store_price_to_variants
                    propagate_parent_store_price_to_variants(instance)
            return resp

    def perform_update(self, serializer):
        instance = serializer.save()
        if getattr(instance.product, 'is_loose_item', False) or instance.product.variants.exists():
            from catalog.pricing_services import propagate_parent_store_price_to_variants
            propagate_parent_store_price_to_variants(instance)

    @action(detail=True, methods=['post'])
    def adjust_stock(self, request, pk=None):
        """
        Manually adjust stock for a specific bin, cycle count, or move to quarantine/bin
        """
        instance = self.get_object()
        action_type = request.data.get('action') # CYCLE_COUNT_EXACT, ADD_STOCK, REDUCE_STOCK, DAMAGE, EXPIRED, MOVE_BIN, etc.
        try:
            from decimal import Decimal
            quantity = Decimal(str(request.data.get('quantity', 0)))
        except (ValueError, TypeError):
            return Response({'error': 'quantity must be a valid number.'}, status=status.HTTP_400_BAD_REQUEST)
            
        inventory_id = request.data.get('inventory_id')
        bin_barcode = request.data.get('bin_barcode')
        
        with transaction.atomic():
            target_prod = instance.product.parent_product if instance.product.parent_product else instance.product
            bin_obj = None
            if bin_barcode:
                bin_obj = _resolve_bin_from_barcode(instance.store, bin_barcode)
                if not bin_obj:
                    return Response({'error': f'Bin {bin_barcode} does not exist in store.'}, status=status.HTTP_400_BAD_REQUEST)

            inv = None
            if inventory_id:
                inv = Inventory.objects.select_for_update().filter(id=inventory_id, store=instance.store, product=target_prod).first()
            elif bin_obj:
                inv = Inventory.objects.select_for_update().filter(store=instance.store, product=target_prod, bin=bin_obj).first()
            else:
                inv = Inventory.objects.select_for_update().filter(store=instance.store, product=target_prod, bin__isnull=False).first() or \
                      Inventory.objects.select_for_update().filter(store=instance.store, product=target_prod).first()
                
            if not inv and action_type in ['ADD_STOCK', 'FOUND', 'CYCLE_COUNT_EXACT']:
                # Reuse idle row if available to avoid accumulating empty rows
                idle_inv = Inventory.objects.select_for_update().filter(
                    store=instance.store, product=target_prod, bin__isnull=True, on_hand=0, reserved=0, quarantined=0
                ).first()
                if idle_inv and bin_obj:
                    idle_inv.bin = bin_obj
                    idle_inv.save()
                    inv = idle_inv
                else:
                    inv = Inventory.objects.create(
                        product=target_prod,
                        store=instance.store,
                        bin=bin_obj,
                        on_hand=0,
                        reserved=0,
                        quarantined=0
                    )
                
            if not inv:
                return Response({'error': 'No inventory record found for adjustment.'}, status=status.HTTP_404_NOT_FOUND)

            if action_type == 'CYCLE_COUNT_EXACT':
                if quantity < 0:
                    return Response({'error': 'Quantity cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)
                if quantity < inv.reserved:
                    return Response({'error': f'Count cannot be less than active reservations ({inv.reserved}).'}, status=status.HTTP_400_BAD_REQUEST)
                diff = quantity - inv.on_hand
                inv.on_hand = quantity
                inv.quarantined = Decimal('0.000')
                bin_barcode_ref = inv.bin.barcode if inv.bin else 'UNASSIGNED'
                
                # Auto-release bin when counted to 0 so the bin is freed up for new stock
                if quantity == Decimal('0.000') and inv.reserved == Decimal('0.000'):
                    inv.bin = None
                    
                inv.save()
                if diff != 0 or quantity == Decimal('0.000'):
                    StockMovement.objects.create(
                        inventory=inv,
                        movement_type='ADJUSTMENT',
                        quantity=diff,
                        reference_id=f'ADMIN_CYCLE_COUNT_BIN_{bin_barcode_ref}',
                        performed_by=request.user
                    )
            elif action_type == 'ADD_STOCK' or action_type == 'FOUND':
                if quantity <= 0:
                    return Response({'error': 'Quantity must be positive.'}, status=status.HTTP_400_BAD_REQUEST)
                bin_barcode_ref = inv.bin.barcode if inv.bin else 'UNASSIGNED'
                inv.on_hand += quantity
                inv.save()
                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='ADJUSTMENT',
                    quantity=quantity,
                    reference_id=f'ADMIN_{action_type}_BIN_{bin_barcode_ref}',
                    performed_by=request.user
                )
            elif action_type == 'REDUCE_STOCK' or action_type == 'LOST_OTHER':
                if quantity <= 0 or quantity > inv.available:
                    return Response({'error': f'Invalid quantity. Max available: {inv.available}.'}, status=status.HTTP_400_BAD_REQUEST)
                bin_barcode_ref = inv.bin.barcode if inv.bin else 'UNASSIGNED'
                inv.on_hand -= quantity
                if inv.on_hand == Decimal('0.000') and inv.reserved == Decimal('0.000') and inv.quarantined == Decimal('0.000'):
                    inv.bin = None
                inv.save()
                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='ADJUSTMENT',
                    quantity=-quantity,
                    reference_id=f'ADMIN_{action_type}_BIN_{bin_barcode_ref}',
                    performed_by=request.user
                )
            elif action_type in ['DAMAGE', 'EXPIRED', 'QUALITY_ISSUE']:
                if quantity <= 0 or quantity > inv.available:
                    return Response({'error': f'Invalid quantity to mark as damaged. Max available: {inv.available}.'}, status=status.HTTP_400_BAD_REQUEST)
                bin_barcode_ref = inv.bin.barcode if inv.bin else 'UNASSIGNED'
                inv.on_hand -= quantity
                if inv.on_hand == Decimal('0.000') and inv.reserved == Decimal('0.000') and inv.quarantined == Decimal('0.000'):
                    inv.bin = None
                inv.save()
                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='DAMAGE',
                    quantity=-quantity,
                    reference_id=f'ADMIN_DAMAGE_{action_type}_BIN_{bin_barcode_ref}',
                    performed_by=request.user
                )
            elif action_type == 'MOVE_BIN':
                target_bin_barcode = request.data.get('target_bin_barcode') or bin_barcode
                if not target_bin_barcode:
                    return Response({'error': 'Target bin barcode is required.'}, status=status.HTTP_400_BAD_REQUEST)
                if quantity <= 0 or quantity > inv.available:
                    return Response({'error': f'Invalid quantity to move. Max available: {inv.available}.'}, status=status.HTTP_400_BAD_REQUEST)
                    
                target_bin_obj = _resolve_bin_from_barcode(instance.store, target_bin_barcode)
                if not target_bin_obj:
                    return Response({'error': f'Target bin {target_bin_barcode} does not exist in store.'}, status=status.HTTP_400_BAD_REQUEST)
                    
                target_inv = Inventory.objects.filter(
                    store=instance.store,
                    product=target_prod,
                    batch=inv.batch,
                    bin=target_bin_obj
                ).first()
                if not target_inv:
                    target_inv = Inventory.objects.create(
                        store=instance.store,
                        product=target_prod,
                        batch=inv.batch,
                        bin=target_bin_obj,
                        on_hand=0,
                        reserved=0,
                        quarantined=0
                    )
                
                source_bin_ref = inv.bin.barcode if inv.bin else 'UNASSIGNED'
                inv.on_hand -= quantity
                if inv.on_hand == Decimal('0.000') and inv.reserved == Decimal('0.000') and inv.quarantined == Decimal('0.000'):
                    inv.bin = None
                inv.save()
                
                target_inv.on_hand += quantity
                target_inv.save()
                
                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='ADJUSTMENT',
                    quantity=-quantity,
                    reference_id=f'ADMIN_MOVE_OUT_TO_{target_bin_obj.barcode}_FROM_{source_bin_ref}',
                    performed_by=request.user
                )
                StockMovement.objects.create(
                    inventory=target_inv,
                    movement_type='ADJUSTMENT',
                    quantity=quantity,
                    reference_id=f'ADMIN_MOVE_IN_TO_{target_bin_obj.barcode}_FROM_{source_bin_ref}',
                    performed_by=request.user
                )
            else:
                return Response({'error': f'Unsupported action type: {action_type}'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = self.get_serializer(instance)
        return Response({'message': 'Stock adjusted successfully.', 'item': serializer.data})

    @action(detail=True, methods=['post'])
    def manage_batch(self, request, pk=None):
        """
        Manually add or update batches and their expiry dates
        """
        instance = self.get_object()
        batch_id = request.data.get('batch_id')
        raw_expiry = request.data.get('expiry_date')
        raw_mfg = request.data.get('manufacture_date')
        expiry_date = parse_indian_date(str(raw_expiry).strip()) if raw_expiry else None
        manufacture_date = parse_indian_date(str(raw_mfg).strip()) if raw_mfg else None
        if raw_expiry and expiry_date is None:
            return Response({'error': 'Invalid expiry_date format.'}, status=status.HTTP_400_BAD_REQUEST)
        if raw_mfg and manufacture_date is None:
            return Response({'error': 'Invalid manufacture_date format.'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            purchase_price = float(request.data.get('purchase_price') or 0.0)
        except (ValueError, TypeError):
            purchase_price = 0.0

        try:
            mrp_val = float(request.data.get('mrp') or 0.0)
        except (ValueError, TypeError):
            mrp_val = 0.0

        raw_batch_sp = request.data.get('selling_price')
        clear_batch_sp = raw_batch_sp in ('', None) and 'selling_price' in request.data
        from core.permissions import can_user_edit_selling_price
        if 'selling_price' in request.data and not can_user_edit_selling_price(request.user, store=instance.store):
            # Allow unchanged existing batch selling_price when employee only updates expiry/qty
            existing_sp = None
            if batch_id:
                target_p = instance.product.parent_product if instance.product.parent_product else instance.product
                ex_b = InventoryBatch.objects.filter(id=batch_id, product__in=[target_p, instance.product]).only('selling_price').first()
                existing_sp = ex_b.selling_price if ex_b else None
            try:
                req_sp = Decimal(str(raw_batch_sp)).quantize(Decimal('0.01')) if raw_batch_sp not in (None, '') else None
            except Exception:
                req_sp = None
            if req_sp != existing_sp:
                return Response(
                    {'error': 'Only Admin, CEO, or authorized Store Manager can set or modify batch selling price.'},
                    status=status.HTTP_403_FORBIDDEN
                )
        try:
            batch_sp_val = Decimal(str(raw_batch_sp)).quantize(Decimal('0.01')) if raw_batch_sp not in (None, '') else None
        except Exception:
            return Response({'error': 'Invalid batch selling_price.'}, status=status.HTTP_400_BAD_REQUEST)
        if batch_sp_val is not None:
            if batch_sp_val <= Decimal('0.00'):
                return Response({'error': 'Batch selling price must be greater than ₹0.'}, status=status.HTTP_400_BAD_REQUEST)
            effective_mrp = Decimal(str(mrp_val)) if mrp_val > 0 else None
            if effective_mrp and batch_sp_val > effective_mrp:
                return Response({'error': f'Batch selling price (₹{batch_sp_val}) cannot exceed batch MRP (₹{effective_mrp}).'}, status=status.HTTP_400_BAD_REQUEST)

        target_prod = instance.product.parent_product if instance.product.parent_product else instance.product
            
        with transaction.atomic():
            if batch_id:
                # Update existing batch (supporting parent-stock batch on loose variant)
                batch = InventoryBatch.objects.filter(
                    id=batch_id,
                    product__in=[target_prod, instance.product]
                ).first()
                if not batch:
                    return Response({'error': 'Batch not found.'}, status=status.HTTP_404_NOT_FOUND)
                if expiry_date is not None:
                    batch.expiry_date = expiry_date
                if manufacture_date is not None:
                    batch.manufacture_date = manufacture_date
                if purchase_price > 0:
                    batch.purchase_price = purchase_price
                if mrp_val > 0:
                    batch.mrp = mrp_val
                if batch_sp_val is not None:
                    batch.selling_price = batch_sp_val
                elif clear_batch_sp:
                    batch.selling_price = None
                batch_number = request.data.get('batch_number')
                if batch_number:
                    batch.batch_number = batch_number
                batch.save()
            else:
                # Create a new batch scoped strictly to target_prod
                batch_number = request.data.get('batch_number')
                if not batch_number:
                    # Use SKU as primary identifier (SKU defaults to barcode if not set)
                    batch_number = f"{instance.product.sku or instance.product.barcode}-B{timezone.now().strftime('%Y%m%d%H%M%S')}"
                    
                batch = InventoryBatch.objects.filter(product=target_prod, batch_number=batch_number).first()
                if batch:
                    if expiry_date is not None:
                        batch.expiry_date = expiry_date
                    if manufacture_date is not None:
                        batch.manufacture_date = manufacture_date
                    if purchase_price > 0:
                        batch.purchase_price = purchase_price
                    if mrp_val > 0:
                        batch.mrp = mrp_val
                    if batch_sp_val is not None:
                        batch.selling_price = batch_sp_val
                    elif clear_batch_sp:
                        batch.selling_price = None
                    batch.save()
                else:
                    batch = InventoryBatch.objects.create(
                        product=target_prod,
                        batch_number=batch_number,
                        expiry_date=expiry_date,
                        manufacture_date=manufacture_date,
                        purchase_price=purchase_price,
                        mrp=mrp_val if mrp_val > 0 else (target_prod.mrp or Decimal('0.00')),
                        selling_price=batch_sp_val,
                    )
                
                try:
                    initial_qty = Decimal(str(request.data.get('quantity') or 0))
                except (ValueError, TypeError):
                    initial_qty = Decimal('0.000')

                bin_barcode = request.data.get('bin_barcode')
                bin_obj = _resolve_bin_from_barcode(instance.store, bin_barcode) if bin_barcode else None
                
                if initial_qty > 0 and bin_obj:
                    inv = Inventory.objects.filter(
                        store=instance.store,
                        product=target_prod,
                        batch=batch,
                        bin=bin_obj
                    ).first()
                    if not inv:
                        inv = Inventory.objects.create(
                            store=instance.store,
                            product=target_prod,
                            batch=batch,
                            bin=bin_obj,
                            on_hand=0,
                            reserved=0,
                            quarantined=0
                        )
                    inv.on_hand += initial_qty
                    inv.save()
                    StockMovement.objects.create(
                        inventory=inv,
                        movement_type='INBOUND',
                        quantity=initial_qty,
                        reference_id=f'BATCH_CREATE_{batch.batch_number}_BIN_{bin_obj.barcode}',
                        performed_by=request.user
                    )
                    
            # Recalculate earliest expiry date for StoreProduct
            earliest_batch = InventoryBatch.objects.filter(
                product=instance.product,
                expiry_date__isnull=False
            ).order_by('expiry_date').first()
            if earliest_batch:
                instance.expiry_date = earliest_batch.expiry_date
                instance.save(update_fields=['expiry_date'])
                
        serializer = self.get_serializer(instance)
        return Response({'message': 'Batch saved successfully.', 'item': serializer.data})

    @action(detail=True, methods=['get'])
    def movements(self, request, pk=None):
        instance = self.get_object()
        target_prod = instance.product.parent_product if instance.product.parent_product else instance.product
        movements = StockMovement.objects.filter(
            inventory__product=target_prod,
            inventory__store=instance.store
        ).select_related('inventory__bin', 'inventory__product', 'performed_by').order_by('-timestamp')[:40]
        serializer = AdminStockMovementSerializer(movements, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def ledger(self, request, pk=None):
        """
        Complete 360-degree chronological transaction ledger for a single product in a specific dark store.
        Aggregates:
        - Running inventory physical stock balance timeline (every movement with running balance)
        - Customer & POS sales orders details
        - Inbound procurement logs and purchase prices
        - Lifetime summary KPIs (Inbounded, Sold, Shrinkage loss, Current Balance)
        """
        instance = self.get_object()
        store = instance.store
        prod = instance.product
        target_prod = prod.parent_product if prod.parent_product else prod
        
        from inventory.models import StockMovement, InboundLog, Inventory
        from orders.models import OrderItem
        from decimal import Decimal

        img = getattr(prod, 'effective_image', None) or prod.image_primary
        img_url = request.build_absolute_uri(img.url) if img else None

        # 1. Fetch current live store inventory snapshot
        current_invs = list(Inventory.objects.filter(store=store, product=target_prod).select_related('bin', 'batch'))
        on_hand_total = sum((inv.on_hand for inv in current_invs), Decimal('0.000'))
        reserved_total = sum((inv.reserved for inv in current_invs), Decimal('0.000'))
        quarantined_total = sum((inv.quarantined for inv in current_invs), Decimal('0.000'))
        available_total = max(Decimal('0.000'), on_hand_total - reserved_total - quarantined_total)

        bins_list = []
        for inv in current_invs:
            if inv.bin and inv.on_hand > Decimal('0.000'):
                bins_list.append({
                    'bin_barcode': inv.bin.barcode,
                    'zone': getattr(inv.bin, 'zone', ''),
                    'on_hand': float(inv.on_hand),
                    'available': float(inv.available)
                })

        # 2. Fetch all physical Stock Movements in ascending order to calculate exact running stock balance
        movements_qs = StockMovement.objects.filter(
            inventory__product=target_prod,
            inventory__store=store
        ).select_related('inventory__bin', 'inventory__batch', 'performed_by').order_by('timestamp', 'id')

        running_bal = Decimal('0.000')
        timeline = []
        total_inbounded = Decimal('0.000')
        total_picking = Decimal('0.000')
        total_damaged = Decimal('0.000')
        total_adjusted = Decimal('0.000')

        for m in movements_qs:
            qty = m.quantity or Decimal('0.000')
            running_bal += qty
            if running_bal < Decimal('0.000'):
                running_bal = Decimal('0.000')

            m_type = (m.movement_type or 'ADJUSTMENT').upper()
            ref = m.reference_id or ''
            
            # Categorize user-friendly event name
            if m_type == 'INBOUND' or 'INBOUND' in ref.upper():
                event_name = 'Inbound Stock'
                category = 'INBOUND'
                total_inbounded += abs(qty)
            elif m_type == 'PICKING' or 'PICK' in ref.upper():
                event_name = 'Order Dispatched'
                category = 'SALE'
                total_picking += abs(qty)
            elif m_type == 'DAMAGE' or 'DAMAGE' in ref.upper() or 'EXPIRE' in ref.upper():
                event_name = 'Damage / Expired Write-off'
                category = 'LOSS'
                total_damaged += abs(qty)
            elif 'CYCLE_COUNT' in ref.upper():
                event_name = 'Cycle Count Adjustment'
                category = 'ADJUSTMENT'
                total_adjusted += qty
            elif 'RESERVE' in ref.upper():
                event_name = 'Order Reserved'
                category = 'RESERVE'
            else:
                event_name = m.get_movement_type_display() if hasattr(m, 'get_movement_type_display') else m_type
                category = 'ADJUSTMENT'
                total_adjusted += qty

            bin_name = m.inventory.bin.barcode if (m.inventory and m.inventory.bin) else None
            batch_num = m.inventory.batch.batch_number if (m.inventory and m.inventory.batch) else None

            staff_name = ''
            if m.performed_by:
                staff_name = f"{m.performed_by.first_name} {m.performed_by.last_name}".strip() or m.performed_by.username
            else:
                staff_name = 'System / Auto'

            timeline.append({
                'id': m.id,
                'timestamp': m.timestamp.isoformat(),
                'category': category,
                'event_name': event_name,
                'movement_type': m_type,
                'quantity': float(qty),
                'running_balance': float(running_bal),
                'reference_id': ref,
                'bin_barcode': bin_name,
                'batch_number': batch_num,
                'performed_by': staff_name
            })

        # Reverse timeline so latest events appear at top for the ledger display
        timeline.reverse()

        # 3. Fetch detailed Customer & POS Sales Orders for this product
        if prod.parent_product:
            order_items_qs = OrderItem.objects.filter(
                order__store=store
            ).filter(
                Q(product=prod) | Q(product=prod.parent_product)
            ).select_related('order', 'product').order_by('-order__created_at')[:200]
        else:
            order_items_qs = OrderItem.objects.filter(
                order__store=store
            ).filter(
                Q(product=prod) | Q(product__parent_product=prod)
            ).select_related('order', 'product').order_by('-order__created_at')[:200]

        sales_list = []
        total_sales_revenue = Decimal('0.00')
        total_sales_units = Decimal('0.000')
        total_sales_cogs = Decimal('0.00')

        for oi in order_items_qs:
            order = oi.order
            q = oi.quantity or Decimal('0.000')
            price = oi.price or Decimal('0.00')
            cost = oi.cost_price or Decimal('0.00')
            line_rev = q * price
            line_cost = q * cost
            profit = line_rev - line_cost

            if order.status == 'DELIVERED':
                total_sales_revenue += line_rev
                total_sales_units += q
                total_sales_cogs += line_cost

            sales_list.append({
                'order_id': order.order_id,
                'order_type': order.order_type,
                'customer_name': order.customer_name or 'Walk-in Customer',
                'customer_phone': order.customer_phone or '',
                'product_name': oi.product.name if oi.product else prod.name,
                'status': order.status,
                'quantity': float(q),
                'price': float(price),
                'cost_price': float(cost),
                'total_amount': float(line_rev),
                'profit': float(profit),
                'created_at': order.created_at.isoformat() if order.created_at else None
            })

        # 4. Fetch Inbound Procurement Logs
        inbound_logs_qs = InboundLog.objects.filter(
            store=store,
            product=target_prod
        ).select_related('bin_location', 'performed_by', 'vendor').order_by('-timestamp')[:100]

        inbounds_list = []
        total_procurement_cost = Decimal('0.00')
        for log in inbound_logs_qs:
            q = log.quantity or Decimal('0.000')
            pp = log.per_piece_price or Decimal('0.00')
            tp = log.total_price or (q * pp)
            total_procurement_cost += tp

            inbounds_list.append({
                'id': log.id,
                'timestamp': log.timestamp.isoformat() if log.timestamp else None,
                'quantity': float(q),
                'per_piece_price': float(pp),
                'total_price': float(tp),
                'mrp': float(log.mrp or prod.mrp or 0.00),
                'bin_barcode': log.bin_location.barcode if log.bin_location else None,
                'manufacture_date': str(log.manufacture_date) if log.manufacture_date else None,
                'expiry_date': str(log.expiry_date) if log.expiry_date else None,
                'performed_by': log.performed_by.username if log.performed_by else 'Vendor Direct',
                'vendor_name': log.vendor.name if log.vendor else 'Store Owned'
            })

        # 5. Product Info & Summary
        summary = {
            'product_id': prod.id,
            'product_name': prod.name,
            'sku': prod.sku or prod.barcode or f'PROD-{prod.id}',
            'barcode': prod.barcode or '',
            'unit': prod.unit or '',
            'weight': prod.weight or '',
            'category_name': prod.category.name if prod.category else 'General',
            'brand_name': prod.brand.name if prod.brand else '',
            'image_url': img_url,
            'mrp': float(prod.mrp or 0.00),
            'selling_price': float(instance.price or prod.mrp or 0.00),
            'store_id': store.id,
            'store_name': store.name,
            'on_hand': float(on_hand_total),
            'reserved': float(reserved_total),
            'quarantined': float(quarantined_total),
            'available': float(available_total),
            'bins': bins_list,
            'total_inbounded_qty': float(total_inbounded),
            'total_sold_qty': float(total_sales_units),
            'total_sales_revenue': float(total_sales_revenue),
            'total_sales_cogs': float(total_sales_cogs),
            'total_gross_profit': float(total_sales_revenue - total_sales_cogs),
            'total_damaged_qty': float(total_damaged),
            'total_timeline_events': len(timeline),
            'total_sales_orders': len(sales_list),
            'total_inbound_shipments': len(inbounds_list)
        }

        return Response({
            'summary': summary,
            'timeline': timeline,
            'sales_orders': sales_list,
            'inbound_logs': inbounds_list
        })

    @action(detail=False, methods=['post'])
    def inbound(self, request):
        """
        Complete manual Inbound Receiving directly from Admin
        """
        from inventory.services import process_inbound_receiving
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        req_store = Store.objects.filter(id=sid).first()
        result, error, status_code = process_inbound_receiving(request.user, request.data, store=req_store)
        if error:
            return Response({'error': error}, status=status_code)
        return Response(result, status=status_code)

    @action(detail=False, methods=['get'])
    def inbound_logs(self, request):
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        qs = InboundLog.objects.all().select_related('product', 'store', 'bin_location', 'performed_by', 'vendor').order_by('-timestamp')
        if sid:
            qs = qs.filter(store_id=sid)
            
        search = request.query_params.get('search')
        if search:
            qs = qs.filter(Q(product__name__icontains=search) | Q(product__sku__icontains=search) | Q(product__barcode__icontains=search))
            
        serializer = AdminInboundLogSerializer(qs[:100], many=True, context={'request': request})
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def adjustment_logs(self, request):
        """
        Store-wide Stock Adjustments & Movement Audit Logs.
        Summarizes and tracks all Cycle Counts, Damaged Goods, Expired Stock, and Manual Adjustments.
        """
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        category_filter = request.query_params.get('category') or request.query_params.get('type')
        search = request.query_params.get('search', '').strip()
        
        base_qs = StockMovement.objects.all().select_related(
            'inventory__product',
            'inventory__store',
            'inventory__bin',
            'inventory__batch',
            'performed_by'
        )

        if sid:
            base_qs = base_qs.filter(inventory__store_id=sid)

        # High-level store metrics
        cycle_count_qs = base_qs.filter(reference_id__icontains='CYCLE_COUNT')
        damage_expired_qs = base_qs.filter(
            Q(movement_type='DAMAGE') | Q(reference_id__icontains='DAMAGE') | Q(reference_id__icontains='EXPIRE')
        )
        adjust_qs = base_qs.filter(movement_type='ADJUSTMENT').exclude(
            Q(reference_id__icontains='CYCLE_COUNT') |
            Q(reference_id__icontains='RESERVE') |
            Q(reference_id__icontains='RELEASE') |
            Q(reference_id__icontains='MOVE') |
            Q(reference_id__icontains='EXC_FRESH')
        )
        inbound_qs = base_qs.filter(Q(movement_type='INBOUND') | Q(reference_id__icontains='INBOUND'))

        # Physical adjustments strictly (Cycle count, Damage, Expiry, Manual physical shrinkage)
        physical_adj_qs = base_qs.exclude(
            Q(movement_type__in=['INBOUND', 'PUTAWAY', 'PICKING']) |
            Q(reference_id__icontains='INBOUND') |
            Q(reference_id__icontains='PICK') |
            Q(reference_id__icontains='RESERVE') |
            Q(reference_id__icontains='RELEASE') |
            Q(reference_id__icontains='MOVE_OUT') |
            Q(reference_id__icontains='MOVE_IN') |
            Q(reference_id__icontains='RELOCAT') |
            Q(reference_id__icontains='EXC_FRESH') |
            Q(reference_id__icontains='ORDER') |
            Q(reference_id__icontains='SALE') |
            Q(reference_id__icontains='DISPATCH') |
            Q(reference_id__icontains='FULFILL')
        )

        # Live quarantined inventory in store
        inv_quarantine_qs = Inventory.objects.filter(quarantined__gt=0)
        if sid:
            inv_quarantine_qs = inv_quarantine_qs.filter(store_id=sid)
        elif not is_global_admin(request.user):
            inv_quarantine_qs = inv_quarantine_qs.filter(store_id__in=get_user_allowed_store_ids(request.user))

        total_quarantined = inv_quarantine_qs.aggregate(total=Sum('quarantined'))['total'] or 0

        summary = {
            'total_adjustments_count': physical_adj_qs.count(),
            'cycle_counts_count': cycle_count_qs.count(),
            'damage_expired_count': damage_expired_qs.count(),
            'damage_expired_qty': float(damage_expired_qs.aggregate(total=Sum(Abs('quantity')))['total'] or 0),
            'manual_adjustments_count': adjust_qs.count(),
            'inbound_count': inbound_qs.count(),
            'live_quarantined_qty': float(total_quarantined),
        }

        # Filter for list results (defaults to physical adjustments, not sales picking)
        filtered_qs = physical_adj_qs
        if category_filter and category_filter != 'ALL':
            if category_filter == 'CYCLE_COUNT':
                filtered_qs = cycle_count_qs
            elif category_filter in ['DAMAGE', 'EXPIRED', 'DAMAGE_EXPIRED']:
                filtered_qs = damage_expired_qs
            elif category_filter == 'ADJUSTMENT':
                filtered_qs = adjust_qs
            elif category_filter == 'INBOUND':
                filtered_qs = inbound_qs
            elif category_filter == 'PICKING':
                filtered_qs = base_qs.filter(Q(movement_type='PICKING') | Q(reference_id__icontains='PICK'))
            else:
                filtered_qs = base_qs.filter(movement_type=category_filter)

        if search:
            filtered_qs = filtered_qs.filter(
                Q(inventory__product__name__icontains=search) |
                Q(inventory__product__sku__icontains=search) |
                Q(inventory__product__barcode__icontains=search) |
                Q(reference_id__icontains=search) |
                Q(inventory__bin__shelf__shelf_code__icontains=search)
            )

        try:
            limit = min(int(request.query_params.get('limit', 150)), 500)
        except (ValueError, TypeError):
            limit = 150

        serializer = AdminStockMovementSerializer(filtered_qs.order_by('-timestamp')[:limit], many=True, context={'request': request})

        return Response({
            'summary': summary,
            'results': serializer.data
        })

    @action(detail=False, methods=['post'])
    def sweep_expired(self, request):
        from inventory.services import sweep_expired_inventory
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        count = sweep_expired_inventory(
            store_id=store_id,
            performed_by=request.user,
            reference_prefix='ADMIN_SWEEP_EXPIRED',
        )
        return Response({'message': f'Quarantined {count} expired units across inventory.'})

    @action(detail=False, methods=['get'])
    def audit_bin(self, request):
        bin_barcode = request.query_params.get('bin_barcode')
        if not bin_barcode:
            return Response({'error': 'bin_barcode is required.'}, status=status.HTTP_400_BAD_REQUEST)
            
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        if not store_id:
            return Response({'error': 'store_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
            
        try:
            store = Store.objects.get(id=store_id)
        except Store.DoesNotExist:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)
            
        bin_obj = _resolve_bin_from_barcode(store, bin_barcode)
        if not bin_obj:
            return Response({'error': f'Bin {bin_barcode} not found.'}, status=status.HTTP_404_NOT_FOUND)
            
        items = Inventory.objects.filter(store=store, bin=bin_obj, on_hand__gt=0).select_related('product', 'batch')
        data = []
        for inv in items:
            data.append({
                'id': inv.id,
                'inventory_id': inv.id,
                'product_id': inv.product.id,
                'product_name': inv.product.name,
                'product_sku': inv.product.sku or inv.product.barcode,
                'product_barcode': inv.product.barcode,
                'product_weight': inv.product.weight,
                'product_image': request.build_absolute_uri(inv.product.image_primary.url) if inv.product.image_primary else None,
                'on_hand': inv.on_hand,
                'reserved': inv.reserved,
                'quarantined': inv.quarantined,
                'available': inv.available,
                'batch_number': inv.batch.batch_number if inv.batch else None,
                'expiry_date': str(inv.batch.expiry_date) if (inv.batch and inv.batch.expiry_date) else None,
                'purchase_price': str(inv.batch.purchase_price) if (inv.batch and inv.batch.purchase_price) else None,
            })
            
        return Response({
            'bin_barcode': bin_obj.barcode,
            'items': data
        })

    @action(detail=False, methods=['post'])
    def move_bin(self, request):
        inventory_id = request.data.get('inventory_id')
        try:
            from decimal import Decimal
            quantity = Decimal(str(request.data.get('quantity') or 0))
        except (ValueError, TypeError):
            return Response({'error': 'Invalid quantity.'}, status=status.HTTP_400_BAD_REQUEST)
            
        target_bin_barcode = request.data.get('target_bin_barcode')
        if not inventory_id or quantity <= 0 or not target_bin_barcode:
            return Response({'error': 'inventory_id, quantity, and target_bin_barcode are required.'}, status=status.HTTP_400_BAD_REQUEST)
            
        with transaction.atomic():
            inv = Inventory.objects.select_for_update().filter(id=inventory_id).first()
            if not inv:
                return Response({'error': 'Source inventory not found.'}, status=status.HTTP_404_NOT_FOUND)
            if not user_can_access_store(request.user, inv.store_id):
                return Response({'error': 'Unauthorized for this store inventory.'}, status=status.HTTP_403_FORBIDDEN)
                
            if quantity > inv.available:
                return Response({'error': f'Cannot move more than available ({inv.available}).'}, status=status.HTTP_400_BAD_REQUEST)
                
            target_bin_obj = _resolve_bin_from_barcode(inv.store, target_bin_barcode)
            if not target_bin_obj:
                return Response({'error': f'Target bin {target_bin_barcode} not found.'}, status=status.HTTP_404_NOT_FOUND)
            if inv.bin_id == target_bin_obj.id:
                return Response({'error': 'Source and target bins are identical.'}, status=status.HTTP_400_BAD_REQUEST)
                
            target_inv = Inventory.objects.select_for_update().filter(
                store=inv.store,
                product=inv.product,
                batch=inv.batch,
                bin=target_bin_obj
            ).first()
            if not target_inv:
                target_inv = Inventory.objects.create(
                    store=inv.store,
                    product=inv.product,
                    batch=inv.batch,
                    bin=target_bin_obj,
                    on_hand=0,
                    reserved=0,
                    quarantined=0
                )
            
            source_bin_ref = inv.bin.barcode if inv.bin else 'UNASSIGNED'
            inv.on_hand -= quantity
            if inv.on_hand == Decimal('0.000') and inv.reserved == Decimal('0.000') and inv.quarantined == Decimal('0.000'):
                inv.bin = None
            inv.save()
            
            target_inv.on_hand += quantity
            target_inv.save()
            
            StockMovement.objects.create(
                inventory=inv,
                movement_type='ADJUSTMENT',
                quantity=-quantity,
                reference_id=f'ADMIN_MOVE_OUT_TO_{target_bin_obj.barcode}_FROM_{source_bin_ref}',
                performed_by=request.user
            )
            StockMovement.objects.create(
                inventory=target_inv,
                movement_type='ADJUSTMENT',
                quantity=quantity,
                reference_id=f'ADMIN_MOVE_IN_TO_{target_bin_obj.barcode}_FROM_{source_bin_ref}',
                performed_by=request.user
            )

        return Response({'message': f'Successfully moved {quantity} units to {target_bin_obj.barcode}'})

    @action(detail=False, methods=['get'])
    def unstocked_catalog(self, request):
        """
        Lists master catalog products that do NOT have active shelf inventory
        in the specified dark store (or across all stores if no store selected).
        Supports search, category filtering, and returns metrics for inventory gap discovery.
        """
        import math
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            return err
            
        search = request.query_params.get('q') or request.query_params.get('search')
        category_id = request.query_params.get('category_id') or request.query_params.get('category')
        
        # Base query: strictly verified & active Retail SKUs (excluding loose variant children and raw FMCG-only data)
        base_qs = Product.objects.filter(
            is_active=True,
            parent_product__isnull=True,
            sku_status__in=['LIVE', 'VERIFIED'],
            category__isnull=False
        ).filter(
            Q(barcode__isnull=False, barcode__gt='') | Q(sku__isnull=False, sku__gt='')
        ).select_related('category', 'brand')
        
        # Exclude products that are already stocked with on_hand > 0 in a shelf bin
        if store_id:
            stocked_prod_ids = Inventory.objects.filter(
                store_id=store_id,
                on_hand__gt=0,
                bin__isnull=False
            ).values_list('product_id', flat=True).distinct()
            
            stocked_parent_ids = Inventory.objects.filter(
                store_id=store_id,
                on_hand__gt=0,
                bin__isnull=False,
                product__parent_product__isnull=False
            ).values_list('product__parent_product_id', flat=True).distinct()
            
            unstocked_qs = base_qs.exclude(id__in=stocked_prod_ids).exclude(id__in=stocked_parent_ids)
            total_stocked_count = base_qs.filter(
                Q(id__in=stocked_prod_ids) | Q(id__in=stocked_parent_ids)
            ).count()
        else:
            stocked_prod_ids = Inventory.objects.filter(
                on_hand__gt=0,
                bin__isnull=False
            ).values_list('product_id', flat=True).distinct()
            stocked_parent_ids = Inventory.objects.filter(
                on_hand__gt=0,
                bin__isnull=False,
                product__parent_product__isnull=False
            ).values_list('product__parent_product_id', flat=True).distinct()
            
            unstocked_qs = base_qs.exclude(id__in=stocked_prod_ids).exclude(id__in=stocked_parent_ids)
            total_stocked_count = base_qs.filter(
                Q(id__in=stocked_prod_ids) | Q(id__in=stocked_parent_ids)
            ).count()

        total_catalog_count = base_qs.count()
        total_unstocked_count = unstocked_qs.count()

        # Apply category filter
        if category_id:
            unstocked_qs = unstocked_qs.filter(category_id=category_id)
            
        # Apply search query
        if search:
            search = search.strip()
            unstocked_qs = unstocked_qs.filter(
                Q(name__icontains=search) | 
                Q(barcode__icontains=search) | 
                Q(sku__icontains=search) |
                Q(brand__name__icontains=search)
            )

        unstocked_qs = unstocked_qs.order_by('-id')

        # Pagination
        try:
            page = max(1, int(request.query_params.get('page', 1)))
        except (ValueError, TypeError):
            page = 1

        try:
            page_size = min(100, max(1, int(request.query_params.get('page_size', 24))))
        except (ValueError, TypeError):
            page_size = 24

        filtered_count = unstocked_qs.count()
        total_pages = max(1, math.ceil(filtered_count / page_size))
        start_idx = (page - 1) * page_size
        end_idx = start_idx + page_size
        page_items = list(unstocked_qs[start_idx:end_idx])

        # Check existing store listings (even if 0 stock or unlinked)
        store_prod_map = {}
        if store_id and page_items:
            store_prods = StoreProduct.objects.filter(
                store_id=store_id, 
                product_id__in=[p.id for p in page_items]
            ).values('product_id', 'price', 'is_active')
            for sp in store_prods:
                store_prod_map[sp['product_id']] = sp

        results = []
        for p in page_items:
            img = getattr(p, 'effective_image', None) or p.image_primary
            img_url = request.build_absolute_uri(img.url) if img else None
            sp_data = store_prod_map.get(p.id)

            results.append({
                'id': p.id,
                'name': p.name,
                'barcode': p.barcode,
                'sku': p.sku or p.barcode,
                'sku_status': p.sku_status,
                'mrp': float(p.mrp or 0.0),
                'net_quantity': float(p.net_quantity or 0.0),
                'unit': p.unit,
                'weight': p.weight,
                'is_food': p.is_food,
                'is_loose_item': p.is_loose_item,
                'shelf_life_value': p.shelf_life_value,
                'shelf_life_unit': p.shelf_life_unit or 'months',
                'category_id': p.category_id,
                'category_name': p.category.name if p.category else 'Uncategorized',
                'brand_name': p.brand.name if p.brand else '',
                'image_url': img_url,
                'has_store_listing': sp_data is not None,
                'store_price': float(sp_data['price']) if sp_data else float(p.mrp or 0.0),
                'is_listed_in_store': sp_data['is_active'] if sp_data else False,
            })

        return Response({
            'count': filtered_count,
            'page': page,
            'total_pages': total_pages,
            'page_size': page_size,
            'metrics': {
                'total_catalog': total_catalog_count,
                'total_stocked': total_stocked_count,
                'total_unstocked': total_unstocked_count,
            },
            'results': results
        })

    @action(detail=False, methods=['get'])
    def asset_valuation(self, request):
        """
        Store-wide Physical Inventory Asset Valuation & Stock Audit.
        Calculates exact financial asset value at purchase price across all items,
        categorized, searchable, and exportable.
        """
        import math
        from decimal import Decimal
        from inventory.models import Inventory, InventoryBatch
        from inventory.services import get_product_weight_ratio
        
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            return err
            
        category_id = request.query_params.get('category_id') or request.query_params.get('category')
        search = (request.query_params.get('search') or request.query_params.get('q') or '').strip()
        sort_by = request.query_params.get('sort_by') or 'asset_value_desc'
        channel_filter = (request.query_params.get('channel') or request.query_params.get('ownership') or 'all').strip().lower()
        export_all = request.query_params.get('export', '').lower() in ['true', '1', 'csv']

        # Step 1: Base inventory queryset for physical stock
        base_inv_qs = Inventory.objects.filter(on_hand__gt=0).select_related(
            'product', 
            'product__category', 
            'product__brand', 
            'product__parent_product',
            'batch', 
            'bin', 
            'store',
            'vendor'
        )
        if store_id:
            base_inv_qs = base_inv_qs.filter(store_id=store_id)
            
        # Global batch price map fallback
        batch_price_map = {}
        for b in InventoryBatch.objects.filter(purchase_price__gt=0).order_by('id').values('product_id', 'purchase_price'):
            batch_price_map[b['product_id']] = Decimal(str(b['purchase_price']))
        for inb in InboundLog.objects.filter(per_piece_price__gt=0).order_by('id').values('product_id', 'per_piece_price'):
            if inb['product_id'] not in batch_price_map:
                batch_price_map[inb['product_id']] = Decimal(str(inb['per_piece_price']))

        # Store product price map for selling price: {(store_id, product_id): sp_dict}
        sp_price_qs = StoreProduct.objects.all().values('store_id', 'product_id', 'id', 'price', 'is_active')
        if store_id:
            sp_price_qs = sp_price_qs.filter(store_id=store_id)
        sp_map = {(sp['store_id'], sp['product_id']): sp for sp in sp_price_qs}

        # Step 2: Aggregate by (store_id, product_id)
        product_agg = {}
        for inv in base_inv_qs:
            prod = inv.product
            key = (inv.store_id, prod.id)
            
            # Resolve purchase price per unit
            pp = Decimal('0.00')
            if inv.batch and inv.batch.purchase_price:
                pp = Decimal(str(inv.batch.purchase_price))
            else:
                target_p_id = getattr(prod, 'parent_product_id', None) or prod.id
                pp = batch_price_map.get(target_p_id, Decimal('0.00'))
                if pp > Decimal('0.00') and target_p_id != prod.id:
                    ratio, _ = get_product_weight_ratio(prod)
                    pp = (pp * ratio).quantize(Decimal('0.01'))
                    
            on_hand = inv.on_hand or Decimal('0.000')
            reserved = inv.reserved or Decimal('0.000')
            quarantined = inv.quarantined or Decimal('0.000')
            available = max(Decimal('0.000'), on_hand - reserved - quarantined)
            line_cost = (on_hand * pp).quantize(Decimal('0.01'))
            
            sp_info = sp_map.get(key, {})
            selling_price = Decimal(str(sp_info.get('price') or prod.mrp or 0.00))
            line_retail = (on_hand * selling_price).quantize(Decimal('0.01'))

            if key not in product_agg:
                img = getattr(prod, 'effective_image', None) or prod.image_primary
                img_url = request.build_absolute_uri(img.url) if img else None
                cat_name = prod.category.name if prod.category else 'Uncategorized'
                cat_id = prod.category_id

                v_type = getattr(inv.vendor, 'vendor_type', None)
                if v_type == 'CONSIGNMENT_PARTNER':
                    ownership_channel = 'CONSIGNMENT'
                elif v_type == 'COMPANY_DISTRIBUTOR':
                    ownership_channel = 'DISTRIBUTOR'
                else:
                    ownership_channel = 'STORE_OWNED'

                product_agg[key] = {
                    'store_product_id': sp_info.get('id'),
                    'store_id': inv.store_id,
                    'store_name': inv.store.name if inv.store else 'Unknown Store',
                    'product_id': prod.id,
                    'product_name': prod.name,
                    'sku': prod.sku or prod.barcode or f'PROD-{prod.id}',
                    'barcode': prod.barcode or '',
                    'category_id': cat_id,
                    'category_name': cat_name,
                    'brand_name': prod.brand.name if prod.brand else '',
                    'unit': prod.unit or '',
                    'weight': prod.weight or '',
                    'image_url': img_url,
                    'on_hand': Decimal('0.000'),
                    'reserved': Decimal('0.000'),
                    'quarantined': Decimal('0.000'),
                    'available': Decimal('0.000'),
                    'purchase_price': pp,
                    'selling_price': selling_price,
                    'mrp': Decimal(str(prod.mrp or 0.00)),
                    'total_asset_value': Decimal('0.00'),
                    'total_retail_value': Decimal('0.00'),
                    'bins': set(),
                    'batches': set(),
                    'ownership_channel': ownership_channel,
                    'vendor_id': inv.vendor_id,
                    'vendor_name': inv.vendor.name if inv.vendor else None,
                }

            agg = product_agg[key]
            agg['on_hand'] += on_hand
            agg['reserved'] += reserved
            agg['quarantined'] += quarantined
            agg['available'] += available
            agg['total_asset_value'] += line_cost
            agg['total_retail_value'] += line_retail
            if pp > agg['purchase_price']:
                agg['purchase_price'] = pp
            if inv.bin and inv.bin.barcode:
                agg['bins'].add(inv.bin.barcode)
            if inv.batch and inv.batch.batch_number:
                agg['batches'].add(inv.batch.batch_number)

        # Convert to list and compute store-wide summary BEFORE filtering
        all_items = list(product_agg.values())
        for item in all_items:
            if item['on_hand'] > Decimal('0.000') and item['total_asset_value'] > Decimal('0.00'):
                item['purchase_price'] = (item['total_asset_value'] / item['on_hand']).quantize(Decimal('0.01'))
        store_total_asset_val = sum((item['total_asset_value'] for item in all_items), Decimal('0.00'))
        store_total_retail_val = sum((item['total_retail_value'] for item in all_items), Decimal('0.00'))
        store_total_units = sum((item['on_hand'] for item in all_items), Decimal('0.000'))
        missing_cost_items = sum(1 for item in all_items if item['purchase_price'] <= Decimal('0.00'))
        
        store_owned_val = sum((item['total_asset_value'] for item in all_items if item['ownership_channel'] == 'STORE_OWNED'), Decimal('0.00'))
        distributor_val = sum((item['total_asset_value'] for item in all_items if item['ownership_channel'] == 'DISTRIBUTOR'), Decimal('0.00'))
        consignment_val = sum((item['total_asset_value'] for item in all_items if item['ownership_channel'] == 'CONSIGNMENT'), Decimal('0.00'))
        net_working_capital = store_owned_val + distributor_val

        summary = {
            'total_asset_value': float(net_working_capital),
            'net_working_capital': float(net_working_capital),
            'store_owned_value': float(store_owned_val),
            'distributor_value': float(distributor_val),
            'consignment_value': float(consignment_val),
            'total_floor_value': float(store_total_asset_val),
            'total_retail_value': float(store_total_retail_val),
            'potential_margin_value': float(store_total_retail_val - store_total_asset_val),
            'potential_margin_percent': round(float((store_total_retail_val - store_total_asset_val) / store_total_retail_val * 100), 2) if store_total_retail_val > 0 else 0.0,
            'total_stock_units': float(store_total_units),
            'total_skus_stocked': len(all_items),
            'missing_cost_count': missing_cost_items,
            'selected_store_id': int(store_id) if store_id else None,
        }

        # Step 3: Apply ownership channel, category and search filters to list
        filtered_items = all_items
        if channel_filter in ['store_owned', 'store']:
            filtered_items = [i for i in filtered_items if i['ownership_channel'] == 'STORE_OWNED']
        elif channel_filter in ['distributor', 'company_distributor']:
            filtered_items = [i for i in filtered_items if i['ownership_channel'] == 'DISTRIBUTOR']
        elif channel_filter in ['consignment', 'vendor', 'consignment_partner']:
            filtered_items = [i for i in filtered_items if i['ownership_channel'] == 'CONSIGNMENT']

        if category_id:
            try:
                c_id = int(category_id)
                filtered_items = [i for i in filtered_items if i['category_id'] == c_id]
            except (ValueError, TypeError):
                pass

        if search:
            s = search.lower()
            filtered_items = [
                i for i in filtered_items
                if s in i['product_name'].lower() or s in (i['sku'] or '').lower() or s in (i['barcode'] or '').lower() or s in i['category_name'].lower()
            ]

        # Calculate asset share percentage
        for item in filtered_items:
            share = (item['total_asset_value'] / store_total_asset_val * 100) if store_total_asset_val > 0 else Decimal('0.00')
            item['asset_share_percent'] = round(float(share), 2)

        # Step 4: Sorting
        if sort_by == 'asset_value_asc':
            filtered_items.sort(key=lambda x: x['total_asset_value'])
        elif sort_by == 'stock_desc':
            filtered_items.sort(key=lambda x: x['on_hand'], reverse=True)
        elif sort_by == 'stock_asc':
            filtered_items.sort(key=lambda x: x['on_hand'])
        elif sort_by == 'cost_desc':
            filtered_items.sort(key=lambda x: x['purchase_price'], reverse=True)
        elif sort_by == 'cost_asc':
            filtered_items.sort(key=lambda x: x['purchase_price'])
        elif sort_by == 'name_asc':
            filtered_items.sort(key=lambda x: x['product_name'].lower())
        else: # 'asset_value_desc' (default)
            filtered_items.sort(key=lambda x: x['total_asset_value'], reverse=True)

        # Step 5: Pagination
        total_count = len(filtered_items)
        if export_all:
            page = 1
            page_size = total_count
            paged_items = filtered_items
            total_pages = 1
        else:
            try:
                page = max(1, int(request.query_params.get('page', 1)))
                page_size = min(200, max(1, int(request.query_params.get('page_size', 50))))
            except (ValueError, TypeError):
                page = 1
                page_size = 50
            total_pages = max(1, math.ceil(total_count / page_size)) if total_count > 0 else 1
            start = (page - 1) * page_size
            end = start + page_size
            paged_items = filtered_items[start:end]

        results = []
        for i in paged_items:
            results.append({
                'store_product_id': i.get('store_product_id'),
                'store_id': i['store_id'],
                'store_name': i['store_name'],
                'product_id': i['product_id'],
                'product_name': i['product_name'],
                'sku': i['sku'],
                'barcode': i['barcode'],
                'category_id': i['category_id'],
                'category_name': i['category_name'],
                'brand_name': i['brand_name'],
                'unit': i['unit'],
                'weight': i['weight'],
                'image_url': i['image_url'],
                'on_hand': float(i['on_hand']),
                'reserved': float(i['reserved']),
                'quarantined': float(i['quarantined']),
                'available': float(i['available']),
                'purchase_price': float(i['purchase_price']),
                'selling_price': float(i['selling_price']),
                'mrp': float(i['mrp']),
                'total_asset_value': float(i['total_asset_value']),
                'total_retail_value': float(i['total_retail_value']),
                'asset_share_percent': i['asset_share_percent'],
                'bins_count': len(i['bins']),
                'bins_list': list(i['bins']),
                'batches_count': len(i['batches']),
                'ownership_channel': i.get('ownership_channel', 'STORE_OWNED'),
                'vendor_id': i.get('vendor_id'),
                'vendor_name': i.get('vendor_name'),
                'is_consignment': i.get('ownership_channel') == 'CONSIGNMENT',
            })

        return Response({
            'summary': summary,
            'count': total_count,
            'page': page,
            'total_pages': total_pages,
            'page_size': page_size,
            'results': results
        })
