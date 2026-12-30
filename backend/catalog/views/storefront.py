import logging
from rest_framework import viewsets
from rest_framework.permissions import AllowAny
from rest_framework.decorators import action
from rest_framework.response import Response
from django.conf import settings
from django.db.models import Q, F
from ..models import Category, Product, Collection, Banner, SearchQuery
from ..serializers import CategorySerializer, ProductSerializer, BannerSerializer, CollectionSerializer
from exidash_backend.pagination import StandardResultsSetPagination
from ..search_utils import (
    clean_search_term,
    build_advanced_search_query,
    build_fuzzy_search_query,
    build_relevance_annotation,
)

logger = logging.getLogger(__name__)

from .pos_actions import PosCatalogMixin
from .gs1_actions import Gs1ActionsMixin
from .feed_actions import StorefrontFeedMixin


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [AllowAny]
    queryset = Category.objects.filter(parent__isnull=True).prefetch_related('subcategories')
    serializer_class = CategorySerializer

    def _resolved_tenant_id(self):
        from core.utils.stores import resolve_request_store, resolve_user_tenant_id, is_global_admin
        user = getattr(self.request, 'user', None)
        if ProductViewSet._is_staff_user(user):
            if is_global_admin(user):
                st = resolve_request_store(self.request, exclude_mega_for_customers=False)
                return st.tenant_id if st else resolve_user_tenant_id(user)
            return resolve_user_tenant_id(user)
        store = resolve_request_store(self.request, exclude_mega_for_customers=True)
        return store.tenant_id if store else None

    def get_queryset(self):
        tid = self._resolved_tenant_id()
        qs = Category.objects.all().prefetch_related('subcategories')
        if tid is not None:
            qs = qs.filter(tenant_id=tid)
        elif not ProductViewSet._is_staff_user(getattr(self.request, 'user', None)):
            return Category.objects.none()
        if self.kwargs.get('pk'):
            return qs
        return qs.filter(parent__isnull=True).order_by('display_order', 'id')

    def list(self, request, *args, **kwargs):
        from django.core.cache import cache
        is_staff = ProductViewSet._is_staff_user(request.user)
        tid = self._resolved_tenant_id()
        if tid is None and not is_staff:
            return Response([])
        cache_key = f"catalog_categories_v3_{'staff' if is_staff else 'cust'}_{tid or 'all'}"
        cached_data = cache.get(cache_key)
        if cached_data is not None:
            return Response(cached_data)
        response = super().list(request, *args, **kwargs)
        cache.set(cache_key, response.data, timeout=600)
        return response

    @action(detail=True, methods=['get'])
    def brands(self, request, pk=None):
        from core.utils.stores import parse_store_id, resolve_request_store
        category = self.get_object()
        is_staff = ProductViewSet._is_staff_user(request.user)
        if is_staff:
            store_id = parse_store_id(request.query_params.get('store_id', None))
            if not store_id and request.user.is_authenticated and getattr(request.user, 'store', None):
                store_id = request.user.store.id
        else:
            store_obj = resolve_request_store(request, exclude_mega_for_customers=True)
            store_id = store_obj.id if store_obj else None
            if not store_id:
                return Response([])

        # Find all active products across 3 category hierarchy levels
        products = Product.objects.filter(
            Q(category=category) | Q(category__parent=category) | Q(category__parent__parent=category),
            sku_status='LIVE',
            is_active=True,
            is_loose_item=False,
            brand__isnull=False
        ).select_related('brand')
        if store_id:
            from django.utils import timezone
            today = timezone.now().date()
            products = products.filter(
                store_products__store_id=store_id,
                store_products__is_active=True,
                store_products__price__gt=0
            ).exclude(
                store_products__store_id=store_id,
                store_products__expiry_date__lt=today
            ).distinct()
        
        # Extract unique brands directly at database level without instantiating Product model objects
        brand_data = (
            products.filter(brand__isnull=False)
            .values('brand_id', 'brand__name', 'brand__image')
            .distinct()
            .order_by('brand__name')
        )
        media_url = getattr(settings, 'MEDIA_URL', '/media/')
        brands_list = [
            {
                'id': b['brand_id'],
                'name': b['brand__name'],
                'image_url': (
                    b['brand__image'] if b['brand__image'].startswith(('http://', 'https://'))
                    else f"{media_url.rstrip('/')}/{b['brand__image'].lstrip('/')}"
                ) if b['brand__image'] else None,
            }
            for b in brand_data
        ]
        return Response(brands_list)


class ProductViewSet(PosCatalogMixin, Gs1ActionsMixin, StorefrontFeedMixin, viewsets.ReadOnlyModelViewSet):
    permission_classes = [AllowAny]
    serializer_class = ProductSerializer
    pagination_class = StandardResultsSetPagination

    @staticmethod
    def _is_staff_user(user):
        return bool(
            user and user.is_authenticated and (
                getattr(user, 'role', None) in ['ADMIN', 'CEO', 'MANAGER', 'EMPLOYEE', 'CASHIER']
                or getattr(user, 'is_staff', False)
                or getattr(user, 'is_superuser', False)
            )
        )

    def get_queryset(self):
        is_staff = self._is_staff_user(self.request.user)
        for_pos = bool(is_staff and str(self.request.query_params.get('for_pos', '')).lower() in ('1', 'true', 'yes'))
        queryset = Product.objects.select_related('category', 'category__parent', 'brand').prefetch_related('store_products', 'inventory', 'variants', 'gallery_images').filter(sku_status='LIVE', is_active=True)
        if not (is_staff and for_pos):
            queryset = queryset.filter(is_loose_item=False)
        if getattr(self, 'action', None) != 'retrieve' and not self.request.query_params.get('include_variants'):
            queryset = queryset.filter(parent_product__isnull=True)
        q = self.request.query_params.get('q', None)
        category_id = self.request.query_params.get('category_id', None)
        
        has_search = False
        clean_q = ''
        if q:
            clean_q = clean_search_term(q)
            if clean_q:
                has_search = True
                # Concurrency-safe query tracking for trending searches (real customers only)
                if len(clean_q) > 2:
                    is_staff = self.request.user.is_authenticated and getattr(self.request.user, 'role', None) != 'CUSTOMER'
                    if not is_staff:
                        from django.db.models import F
                        search_query, created = SearchQuery.objects.get_or_create(query=clean_q[:150])
                        if not created:
                            SearchQuery.objects.filter(id=search_query.id).update(count=F('count') + 1)

                search_query_filter = build_advanced_search_query(clean_q)
                relevance_expr = build_relevance_annotation(clean_q)
                matched_qs = queryset.filter(search_query_filter)

                # Fuzzy fallback if exact search returned 0 items (e.g. typos like 'amull', 'biskit')
                # Use slice-based check to avoid a redundant COUNT query (N+1 fix)
                _sample = list(matched_qs[:1])
                if not _sample:
                    fuzzy_filter = build_fuzzy_search_query(clean_q)
                    if fuzzy_filter:
                        matched_qs = queryset.filter(fuzzy_filter)

                queryset = matched_qs.annotate(relevance=relevance_expr)
        
        if category_id:
            queryset = queryset.filter(
                Q(category_id=category_id) | 
                Q(category__parent_id=category_id) | 
                Q(category__parent__parent_id=category_id)
            )
            
        brand_query = self.request.query_params.get('brand_ids') or self.request.query_params.get('brand_id') or self.request.query_params.get('brand')
        if brand_query:
            tokens = [b.strip() for b in str(brand_query).split(',') if b.strip()]
            numeric_ids = [int(t) for t in tokens if t.isdigit()]
            name_tokens = [t for t in tokens if not t.isdigit()]
            brand_filter = Q()
            if numeric_ids:
                brand_filter |= Q(brand_id__in=numeric_ids)
            if name_tokens:
                name_q = Q()
                for name in name_tokens:
                    name_q |= Q(brand__name__iexact=name)
                brand_filter |= name_q
            if brand_filter:
                queryset = queryset.filter(brand_filter)
            
        is_staff = self._is_staff_user(self.request.user)
        from core.utils.stores import parse_store_id, resolve_request_store
        if is_staff:
            store_id = parse_store_id(self.request.query_params.get('store_id', None))
        else:
            resolved_store = resolve_request_store(self.request, exclude_mega_for_customers=True)
            store_id = resolved_store.id if resolved_store else None

        if store_id:
            from django.utils import timezone
            today = timezone.now().date()
            queryset = queryset.filter(
                Q(
                    store_products__store_id=store_id,
                    store_products__is_active=True,
                    store_products__price__gt=0
                ) | Q(
                    variants__store_products__store_id=store_id,
                    variants__store_products__is_active=True,
                    variants__store_products__price__gt=0
                ) | Q(
                    parent_product__store_products__store_id=store_id,
                    parent_product__store_products__is_active=True,
                    parent_product__store_products__price__gt=0
                )
            ).exclude(
                store_products__store_id=store_id,
                store_products__expiry_date__lt=today
            ).distinct()
        elif not is_staff:
            # Customers/anonymous must never browse unscoped or Mega Store catalogs without an active fulfillment store
            return Product.objects.none()
            
        if has_search:
            # If search yielded 0 results for a customer, record it in ZeroSearchResult for inventory gap discovery
            if not queryset.exists() and len(clean_q) > 2 and not is_staff:
                try:
                    from catalog.models import ZeroSearchResult
                    from warehouse.models import Store
                    from django.db.models import F
                    z_store = Store.objects.filter(id=store_id).first() if store_id else None
                    zsr, z_created = ZeroSearchResult.objects.get_or_create(query=clean_q[:150], store=z_store)
                    if not z_created:
                        ZeroSearchResult.objects.filter(id=zsr.id).update(count=F('count') + 1)
                except Exception as e:
                    logger.debug("ZeroSearchResult tracking failed for query '%s': %s", clean_q, e)

            sort = self.request.query_params.get('sort') or self.request.query_params.get('ordering')
            if sort in ('price_asc', 'price', '+price'):
                return queryset.distinct().order_by('mrp', 'id')
            elif sort in ('price_desc', '-price'):
                return queryset.distinct().order_by('-mrp', 'id')
            elif sort in ('name_asc', 'name', '+name'):
                return queryset.distinct().order_by('name', 'id')
            elif sort in ('newest', '-id'):
                return queryset.distinct().order_by('-id')
            return queryset.distinct().order_by('-relevance', 'id')

        sort = self.request.query_params.get('sort') or self.request.query_params.get('ordering')
        if sort in ('price_asc', 'price', '+price'):
            return queryset.order_by('mrp', 'id')
        elif sort in ('price_desc', '-price'):
            return queryset.order_by('-mrp', 'id')
        elif sort in ('name_asc', 'name', '+name'):
            return queryset.order_by('name', 'id')
        elif sort in ('newest', '-id'):
            return queryset.order_by('-id')
        return queryset.order_by('id')


class BannerViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [AllowAny]
    serializer_class = BannerSerializer

    def _resolved_store_id(self):
        from core.utils.stores import parse_store_id, resolve_request_store
        is_staff = ProductViewSet._is_staff_user(self.request.user)
        if is_staff:
            sid = parse_store_id(self.request.query_params.get('store_id', None))
            if not sid and self.request.user.is_authenticated and getattr(self.request.user, 'store', None):
                sid = self.request.user.store.id
            return sid, is_staff
        store_obj = resolve_request_store(self.request, exclude_mega_for_customers=True)
        return (store_obj.id if store_obj else None), is_staff

    def get_queryset(self):
        store_id, is_staff = self._resolved_store_id()
        if not store_id and not is_staff:
            return Banner.objects.none()
        qs = Banner.objects.filter(is_active=True)
        if store_id:
            qs = qs.filter(Q(store_id=store_id) | Q(store_id__isnull=True))
        return qs

    def list(self, request, *args, **kwargs):
        from django.core.cache import cache
        store_id, is_staff = self._resolved_store_id()
        cache_key = f"catalog_banners_{store_id or ('staff_all' if is_staff else 'none')}"
        cached_data = cache.get(cache_key)
        if cached_data is not None:
            return Response(cached_data)
        response = super().list(request, *args, **kwargs)
        cache.set(cache_key, response.data, timeout=600)
        return response


class CollectionViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [AllowAny]
    serializer_class = CollectionSerializer
    lookup_field = 'slug'

    def _resolved_store_id(self):
        from core.utils.stores import parse_store_id, resolve_request_store
        is_staff = ProductViewSet._is_staff_user(self.request.user)
        if is_staff:
            store_id = parse_store_id(self.request.query_params.get('store_id', None))
            if not store_id and self.request.user.is_authenticated and getattr(self.request.user, 'store', None):
                store_id = self.request.user.store.id
            return store_id, is_staff
        store_obj = resolve_request_store(self.request, exclude_mega_for_customers=True)
        return (store_obj.id if store_obj else None), is_staff

    def get_queryset(self):
        store_id, is_staff = self._resolved_store_id()
        if not store_id and not is_staff:
            return Collection.objects.none()

        qs = Collection.objects.filter(is_active=True)
        if store_id:
            qs = qs.filter(Q(store_id=store_id) | Q(store_id__isnull=True))
        return qs

    def list(self, request, *args, **kwargs):
        from django.core.cache import cache
        store_id, is_staff = self._resolved_store_id()
        cache_key = f"catalog_collections_{store_id or ('staff_all' if is_staff else 'none')}"
        cached_data = cache.get(cache_key)
        if cached_data is not None:
            return Response(cached_data)
        response = super().list(request, *args, **kwargs)
        cache.set(cache_key, response.data, timeout=600)
        return response
