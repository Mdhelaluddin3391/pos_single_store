
from django.db import transaction
from django.db.models import Count, Q
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response

from catalog.models import Banner, Category, Collection, Brand
from warehouse.models import Store
from core.admin_serializers import (
    AdminBannerSerializer,
    AdminBrandSerializer,
    AdminCategorySerializer,
    AdminCollectionSerializer,
)
from core.permissions import (
    IsStaffOrAdmin,
    IsManagerOrAdmin,
    IsEmployeeOrManager,
    IsCentralCatalogWriteOrReadOnly,
    IsCentralCatalogManagerOrReadOnly,
    IsTaxonomyCreateAllowed,
    IsTaxonomyDeleteAllowed,
    get_taxonomy_permissions_for_user,
)
from core.utils.stores import resolve_authorized_store_id


class AdminBrandViewSet(viewsets.ModelViewSet):
    permission_classes = [IsCentralCatalogManagerOrReadOnly]
    serializer_class = AdminBrandSerializer
    pagination_class = None

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsStaffOrAdmin()]
        if getattr(self, 'action', None) == 'create':
            return [IsTaxonomyCreateAllowed()]
        if getattr(self, 'action', None) == 'destroy':
            return [IsTaxonomyDeleteAllowed()]
        return [IsCentralCatalogManagerOrReadOnly()]

    def create(self, request, *args, **kwargs):
        from core.utils.tenant_scope import filter_queryset_by_tenant
        name = str(request.data.get('name') or '').strip()
        if not name:
            return Response({'error': 'Brand name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        existing = filter_queryset_by_tenant(Brand.objects.filter(name__iexact=name), request).first()
        if existing:
            data = self.get_serializer(existing).data
            data['already_existed'] = True
            return Response(data, status=status.HTTP_200_OK)
        return super().create(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        brand = self.get_object()
        prod_count = brand.products.count()
        pos_count = brand.pos_items.count() if hasattr(brand, 'pos_items') else 0
        if prod_count > 0 or pos_count > 0:
            parts = []
            if prod_count > 0:
                parts.append(f"{prod_count} catalog SKU(s)")
            if pos_count > 0:
                parts.append(f"{pos_count} POS item(s)")
            return Response(
                {
                    'error': f'Cannot delete "{brand.name}" because it is linked to {" and ".join(parts)}. Reassign those items first.',
                    'products_count': prod_count,
                    'pos_items_count': pos_count,
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)

    def get_queryset(self):
        from core.utils.tenant_scope import filter_queryset_by_tenant
        qs = Brand.objects.annotate(
            products_count=Count('products', distinct=True),
            active_products_count=Count('products', filter=Q(products__is_active=True), distinct=True),
            pos_items_count=Count('pos_items', distinct=True),
        ).order_by('name')
        return filter_queryset_by_tenant(qs, self.request)

    def perform_create(self, serializer):
        from core.utils.tenant_scope import resolve_create_tenant
        serializer.save(tenant=resolve_create_tenant(self.request))


class AdminCategoryViewSet(viewsets.ModelViewSet):
    permission_classes = [IsCentralCatalogManagerOrReadOnly]
    queryset = Category.objects.select_related('parent', 'parent__parent').all().order_by('display_order', 'id')
    serializer_class = AdminCategorySerializer
    pagination_class = None

    def get_queryset(self):
        from core.utils.tenant_scope import filter_queryset_by_tenant
        return filter_queryset_by_tenant(self.queryset.all(), self.request)

    def perform_create(self, serializer):
        from core.utils.tenant_scope import resolve_create_tenant
        serializer.save(tenant=resolve_create_tenant(self.request))

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsStaffOrAdmin()]
        if getattr(self, 'action', None) == 'create':
            return [IsTaxonomyCreateAllowed()]
        if getattr(self, 'action', None) == 'destroy':
            return [IsTaxonomyDeleteAllowed()]
        return [IsCentralCatalogManagerOrReadOnly()]

    @staticmethod
    def _parse_parent_and_validate_level(raw_parent, current_obj=None):
        """Returns (parent_obj, computed_level, error_response)."""
        if raw_parent in (None, '', 'null', 'None'):
            return None, 'L1', None
        if isinstance(raw_parent, dict):
            raw_parent = raw_parent.get('id')
        try:
            pid = int(raw_parent)
        except (TypeError, ValueError):
            return None, None, Response({'error': 'Invalid parent category ID.'}, status=status.HTTP_400_BAD_REQUEST)

        parent_obj = Category.objects.select_related('parent', 'parent__parent').filter(id=pid).first()
        if not parent_obj:
            return None, None, Response({'error': 'Selected parent category does not exist.'}, status=status.HTTP_400_BAD_REQUEST)

        # Prevent circular parenting
        if current_obj is not None:
            curr = parent_obj
            seen = set()
            while curr and curr.id not in seen:
                if curr.id == current_obj.id:
                    return None, None, Response(
                        {'error': 'A category cannot be placed inside itself or one of its own subcategories.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                seen.add(curr.id)
                curr = curr.parent

        # Compute depth strictly (max 3 levels: L1 -> L2 -> L3)
        depth = 1
        curr = parent_obj
        seen = set()
        while curr and curr.id not in seen:
            seen.add(curr.id)
            depth += 1
            curr = curr.parent
        if depth > 3:
            return None, None, Response(
                {'error': 'Maximum 3 category levels are supported (L1 > L2 > L3). Select an L1 or L2 parent.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return parent_obj, f'L{depth}', None

    def create(self, request, *args, **kwargs):
        name = str(request.data.get('name') or '').strip()
        if not name:
            return Response({'error': 'Category name is required.'}, status=status.HTTP_400_BAD_REQUEST)

        parent_obj, computed_level, err = self._parse_parent_and_validate_level(request.data.get('parent'))
        if err:
            return err

        from core.utils.tenant_scope import filter_queryset_by_tenant
        existing = filter_queryset_by_tenant(Category.objects.filter(name__iexact=name, parent=parent_obj), request).first()
        if existing:
            data = self.get_serializer(existing).data
            data['already_existed'] = True
            return Response(data, status=status.HTTP_200_OK)

        mutable = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        mutable['name'] = name
        mutable['parent'] = parent_obj.id if parent_obj else None
        mutable['level'] = computed_level
        if not mutable.get('display_order'):
            mutable['display_order'] = Category.objects.filter(parent=parent_obj).count() + 1

        serializer = self.get_serializer(data=mutable)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        from catalog.signals import _clear_catalog_caches
        _clear_catalog_caches()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        partial = kwargs.pop('partial', False)
        mutable = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)

        if 'parent' in mutable:
            parent_obj, computed_level, err = self._parse_parent_and_validate_level(mutable.get('parent'), current_obj=instance)
            if err:
                return err
            mutable['parent'] = parent_obj.id if parent_obj else None
            mutable['level'] = computed_level

        serializer = self.get_serializer(instance, data=mutable, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        from catalog.signals import _clear_catalog_caches
        _clear_catalog_caches()
        return Response(serializer.data)

    def destroy(self, request, *args, **kwargs):
        cat = self.get_object()
        sub_count = cat.subcategories.count()
        prod_count = cat.products.count() if hasattr(cat, 'products') else 0
        if prod_count == 0:
            from catalog.models import Product
            prod_count = Product.objects.filter(category=cat).count()
        pos_count = cat.pos_items.count() if hasattr(cat, 'pos_items') else 0

        if sub_count > 0 or prod_count > 0 or pos_count > 0:
            parts = []
            if sub_count > 0:
                parts.append(f"{sub_count} subcategory(ies)")
            if prod_count > 0:
                parts.append(f"{prod_count} catalog SKU(s)")
            if pos_count > 0:
                parts.append(f"{pos_count} POS item(s)")
            return Response(
                {
                    'error': f'Cannot delete "{cat.name}" because it contains {" and ".join(parts)}. Move or delete them first.',
                    'subcategories_count': sub_count,
                    'products_count': prod_count,
                    'pos_items_count': pos_count,
                },
                status=status.HTTP_409_CONFLICT,
            )
        from catalog.signals import _clear_catalog_caches
        res = super().destroy(request, *args, **kwargs)
        _clear_catalog_caches()
        return res

    @action(detail=False, methods=['get'], url_path='check_children')
    def check_children(self, request):
        """Fast endpoint for item registration forms & mobile app to inspect child categories & duplicates."""
        raw_parent = request.query_params.get('parent_id')
        q = str(request.query_params.get('q') or '').strip()
        if raw_parent in (None, '', 'null', 'root'):
            qs = Category.objects.filter(parent__isnull=True)
        else:
            try:
                qs = Category.objects.filter(parent_id=int(raw_parent))
            except (TypeError, ValueError):
                return Response({'error': 'Invalid parent_id'}, status=status.HTTP_400_BAD_REQUEST)
        if q:
            qs = qs.filter(name__icontains=q)
        qs = qs.order_by('display_order', 'name')
        return Response({
            'count': qs.count(),
            'children': self.get_serializer(qs, many=True).data,
            'permissions': get_taxonomy_permissions_for_user(request.user),
        })

    @action(detail=False, methods=['get'], url_path='permissions')
    def permissions_info(self, request):
        return Response(get_taxonomy_permissions_for_user(request.user))

    def get_serializer_context(self):
        ctx = super().get_serializer_context() if hasattr(self, 'request') else {}
        from ..admin_serializers.catalog import (
            get_category_product_counts,
            get_category_pos_item_counts,
            get_category_direct_counts,
        )
        ctx['category_product_counts'] = get_category_product_counts()
        ctx['category_pos_item_counts'] = get_category_pos_item_counts()
        ctx['category_direct_counts'] = get_category_direct_counts()
        return ctx

    @action(detail=False, methods=['post'], url_path='reorder')
    def reorder(self, request):
        items = request.data
        if not isinstance(items, list):
            return Response({'error': 'Expected a list of categories or IDs'}, status=status.HTTP_400_BAD_REQUEST)
        
        from django.db import transaction
        from catalog.signals import _clear_catalog_caches
        with transaction.atomic():
            if items and isinstance(items[0], dict):
                for item in items:
                    cat_id = item.get('id')
                    order = item.get('display_order', 0)
                    if cat_id is not None:
                        Category.objects.filter(id=cat_id).update(display_order=order)
            elif items and isinstance(items[0], (int, str)):
                for index, cat_id in enumerate(items, start=1):
                    Category.objects.filter(id=cat_id).update(display_order=index)
        _clear_catalog_caches()
        return Response({'status': 'success', 'message': 'Categories reordered successfully'})


class AdminCollectionViewSet(viewsets.ModelViewSet):
    permission_classes = [IsCentralCatalogManagerOrReadOnly]
    serializer_class = AdminCollectionSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import filter_queryset_by_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        qs = filter_queryset_by_tenant(Collection.objects.all(), self.request, field='store__tenant_id')
        if sid:
            return qs.filter(store_id=sid).order_by('-id')
        return qs.order_by('-id')

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied, ValidationError
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first() if sid else None
        if sid and not store:
            raise ValidationError({'store': 'Invalid store ID.'})
        serializer.save(store=store)


class AdminBannerViewSet(viewsets.ModelViewSet):
    permission_classes = [IsCentralCatalogManagerOrReadOnly]
    serializer_class = AdminBannerSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import filter_queryset_by_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        qs = filter_queryset_by_tenant(Banner.objects.all(), self.request, field='store__tenant_id')
        if sid:
            return qs.filter(store_id=sid).order_by('order', '-created_at')
        return qs.order_by('order', '-created_at')

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first() if sid else None
        serializer.save(store=store)


def _filter_admin_product_queryset(qs, query_params):
    """Shared Admin Catalog queryset filter used by both table pagination and Excel export."""
    q = query_params.get('q') or query_params.get('search') or query_params.get('query')
    barcode = query_params.get('barcode', None) or query_params.get('sku', None)
    category_id = query_params.get('category_id', None)
    brand_id = query_params.get('brand_id', None)
    is_active = query_params.get('is_active', None)
    is_food = query_params.get('is_food', None)
    sku_status_param = query_params.get('sku_status', None)
    fmcg_product_id = query_params.get('fmcg_product_id', None) or query_params.get('gs1_record_id', None)
    department = query_params.get('department', None)
    is_featured = query_params.get('is_featured', None)
    is_loose_item = query_params.get('is_loose_item', None)
    has_gs1 = query_params.get('has_gs1', None)
    if has_gs1 is None:
        has_gs1 = query_params.get('gs1_linked', None)
    variant_group = query_params.get('variant_group', None)
    has_variants = query_params.get('has_variants', None)
    if has_variants is None:
        has_variants = query_params.get('with_variants', None)

    if sku_status_param and sku_status_param.upper() != 'ALL':
        statuses = [s.strip().upper() for s in sku_status_param.split(',') if s.strip()]
        if statuses:
            qs = qs.filter(sku_status__in=statuses)
    if fmcg_product_id and str(fmcg_product_id).isdigit():
        qs = qs.filter(gs1_record_id=int(fmcg_product_id))
    if department:
        qs = qs.filter(department__iexact=department.strip())
    if is_featured is not None and str(is_featured).lower() in ('true', 'false', '1', '0'):
        qs = qs.filter(is_featured=str(is_featured).lower() in ('true', '1'))

    has_search = False
    if q and q.strip():
        from catalog.search_utils import clean_search_term, build_advanced_search_query, build_fuzzy_search_query, build_relevance_annotation
        clean_q = clean_search_term(q)
        if clean_q:
            has_search = True
            search_filter = build_advanced_search_query(clean_q)
            relevance_expr = build_relevance_annotation(clean_q)
            matched_qs = qs.filter(search_filter)
            if not matched_qs.exists():
                fuzzy_filter = build_fuzzy_search_query(clean_q)
                if fuzzy_filter:
                    matched_qs = qs.filter(fuzzy_filter)
            qs = matched_qs.annotate(relevance=relevance_expr)
    if barcode:
        from catalog.barcode_services import normalize_barcode, get_barcode_candidates
        clean_b = normalize_barcode(barcode)
        cands = get_barcode_candidates(clean_b) if clean_b else [barcode]
        qs = qs.filter(Q(barcode__in=cands) | Q(sku__in=cands) | Q(barcode__icontains=clean_b) | Q(sku__icontains=clean_b))
    if category_id and str(category_id).strip().isdigit():
        cid = int(str(category_id).strip())
        qs = qs.filter(
            Q(category_id=cid) |
            Q(category__parent_id=cid) |
            Q(category__parent__parent_id=cid)
        )
    if brand_id and str(brand_id).strip().isdigit():
        qs = qs.filter(brand_id=int(str(brand_id).strip()))
    if is_active is not None:
        qs = qs.filter(is_active=str(is_active).lower() in ('true', '1'))
    if is_food is not None:
        qs = qs.filter(is_food=str(is_food).lower() in ('true', '1'))
    if is_loose_item is not None and str(is_loose_item).lower() in ('true', 'false', '1', '0'):
        qs = qs.filter(is_loose_item=str(is_loose_item).lower() in ('true', '1'))
    if has_gs1 is not None and str(has_gs1).lower() in ('true', 'false', '1', '0'):
        qs = qs.filter(gs1_record__isnull=(str(has_gs1).lower() not in ('true', '1')))
    if variant_group:
        qs = qs.filter(variant_group=variant_group.strip())
    if has_variants is not None and str(has_variants).lower() in ('true', 'false', '1', '0'):
        if str(has_variants).lower() in ('true', '1'):
            qs = qs.filter(
                (Q(variant_group__isnull=False) & ~Q(variant_group=''))
                | Q(parent_product__isnull=False)
                | Q(variants__isnull=False)
            )
        else:
            qs = qs.filter((Q(variant_group__isnull=True) | Q(variant_group='')) & Q(parent_product__isnull=True) & Q(variants__isnull=True))

    qs = qs.distinct()
    if has_search:
        return qs.order_by('-relevance', '-id')
    return qs
