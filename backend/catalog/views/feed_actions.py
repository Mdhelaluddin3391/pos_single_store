import logging
import random
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db.models import Q
from ..models import Category, Product, Collection, Banner, SearchQuery
from ..serializers import CategorySerializer, ProductSerializer, BannerSerializer, CollectionSerializer
from orders.services import get_user_cart_category_and_product_ids
from users.services import get_user_wishlist_category_and_product_ids
from ..search_utils import (
    clean_search_term,
    build_advanced_search_query,
    build_fuzzy_search_query,
    get_did_you_mean_suggestion,
    build_relevance_annotation,
    extract_matched_field,
)

logger = logging.getLogger(__name__)


class StorefrontFeedMixin:
    @action(detail=False, methods=['get'])
    def suggestions(self, request):
        """
        Fast autocomplete & product suggestions endpoint for Customer App & POS.
        Returns top 4-5 relevant suggestions with prices, stock, images, and matching field badges.
        Fully batched (< 3 queries) and cached in Redis.
        """
        q = request.query_params.get('q', '').strip()
        store_id = request.query_params.get('store_id', None)
        try:
            limit = min(max(int(request.query_params.get('limit', 5)), 1), 10)
        except (ValueError, TypeError):
            limit = 5

        if not q:
            return Response({
                'query': '',
                'did_you_mean': None,
                'suggestions': [],
                'autocomplete': [],
                'filter_chips': {'categories': [], 'brands': []}
            })

        clean_q = clean_search_term(q)
        is_staff = self._is_staff_user(request.user)
        from core.utils.stores import resolve_request_store
        store_obj = resolve_request_store(request, explicit_store_id=store_id, exclude_mega_for_customers=True)
        resolved_sid = store_obj.id if store_obj else 0

        if not store_obj and not is_staff:
            return Response({
                'query': q,
                'did_you_mean': None,
                'suggestions': [],
                'autocomplete': [],
                'filter_chips': {'categories': [], 'brands': []}
            })

        # Fast Redis cache lookup (60 seconds TTL)
        from django.core.cache import cache
        include_vars = bool(request.query_params.get('include_variants'))
        for_pos = bool(is_staff and str(request.query_params.get('for_pos', '')).lower() in ('1', 'true', 'yes'))
        allowed_statuses = ['LIVE', 'POS_ONLY'] if for_pos else ['LIVE']
        safe_q = clean_q.replace(' ', '_')
        cache_key = f"sugg:{resolved_sid}:{safe_q}:{limit}:{1 if include_vars else 0}:{1 if is_staff else 0}:{1 if for_pos else 0}"
        cached_result = None if for_pos else cache.get(cache_key)
        if cached_result is not None:
            return Response(cached_result)

        search_filter = build_advanced_search_query(clean_q)
        relevance_expr = build_relevance_annotation(clean_q)

        qs_filters = {'sku_status__in': allowed_statuses, 'is_active': True}
        if not for_pos:
            qs_filters['is_loose_item'] = False

        queryset = (
            Product.objects.select_related('brand', 'category', 'category__parent')
            .prefetch_related('store_products', 'variants', 'variants__store_products')
            .filter(**qs_filters)
            .filter(search_filter)
            .annotate(relevance=relevance_expr)
            .order_by('-relevance', 'id')
            .distinct()
        )
        if not include_vars:
            queryset = queryset.filter(parent_product__isnull=True)

        # Resolve store object imports for accurate stock and pricing
        from catalog.models import StoreProduct
        from inventory.models import Inventory
        from inventory.services import get_product_weight_ratio
        from catalog.pricing_services import calculate_child_store_price
        from django.utils import timezone
        from django.db.models import Sum, F
        from decimal import Decimal

        matched_products = list(queryset[:limit * 3])
        did_you_mean = None
        if not matched_products:
            did_you_mean = get_did_you_mean_suggestion(clean_q)
            fuzzy_filter = build_fuzzy_search_query(clean_q)
            if fuzzy_filter:
                fuzzy_qs = (
                    Product.objects.select_related('brand', 'category', 'category__parent')
                    .prefetch_related('store_products', 'variants', 'variants__store_products')
                    .filter(**qs_filters)
                    .filter(fuzzy_filter)
                    .annotate(relevance=relevance_expr)
                    .order_by('-relevance', 'id')
                    .distinct()
                )
                if not include_vars:
                    fuzzy_qs = fuzzy_qs.filter(parent_product__isnull=True)
                matched_products = list(fuzzy_qs[:limit * 3])

        # Batch-prefetch StoreProducts and Inventory for all products and variants
        all_involved = set()
        product_variants_map = {}
        for p in matched_products:
            all_involved.add(p)
            v_list = [
                v for v in p.variants.all()
                if v.sku_status in allowed_statuses and v.is_active and (for_pos or not getattr(v, 'is_loose_item', False))
            ]
            product_variants_map[p.id] = v_list
            all_involved.update(v_list)

        sp_map = {}
        if all_involved:
            sp_qs = StoreProduct.objects.filter(product__in=all_involved)
            if store_obj:
                sp_qs = sp_qs.filter(store=store_obj)
            for sp in sp_qs:
                if sp.product_id not in sp_map or (store_obj and sp.store_id == store_obj.id):
                    sp_map[sp.product_id] = sp

        today = timezone.now().date()
        from collections import defaultdict
        inv_map = defaultdict(Decimal)
        if all_involved:
            inv_qs = Inventory.objects.filter(product__in=all_involved).filter(
                Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today)
            ).exclude(bin__shelf__rack__zone__code__iexact='DMG')
            if store_obj:
                inv_qs = inv_qs.filter(store=store_obj)
            for row in inv_qs.values('product_id', 'on_hand', 'reserved', 'quarantined'):
                avail = (row['on_hand'] or Decimal('0.000')) - (row['reserved'] or Decimal('0.000')) - (row['quarantined'] or Decimal('0.000'))
                if avail > Decimal('0.000'):
                    inv_map[row['product_id']] += avail

        def _resolve_stock(prod):
            direct = inv_map.get(prod.id, Decimal('0.000'))
            if direct > Decimal('0.000'):
                return int(direct)
            ratio, parent = get_product_weight_ratio(prod)
            if parent and ratio > Decimal('0.000'):
                p_avail = inv_map.get(parent.id, Decimal('0.000'))
                if p_avail > Decimal('0.000'):
                    return int(Decimal(p_avail) / ratio)
            return 0

        def _sort_weight(v):
            try:
                qty = float(v.net_quantity or 0)
            except (ValueError, TypeError):
                qty = 0.0
            unit = (v.unit or '').strip().lower()
            if unit in ['kg', 'l', 'ltr', 'liter', 'litre']:
                return qty * 1000.0
            return qty

        suggestions_data = []
        eligible_products = []
        autocomplete_set = set()

        # Include lean POS-only & loose items when POS terminal searches
        if for_pos and store_obj:
            from pos.models import PosItem
            from pos.services import serialize_pos_item_for_billing
            pos_matches = (
                PosItem.objects.filter(store=store_obj, is_active=True, linked_online_product__isnull=True)
                .filter(
                    Q(name__icontains=clean_q)
                    | Q(barcode__icontains=clean_q)
                    | Q(search_keywords__icontains=clean_q)
                )
                .select_related('category', 'brand')
                .prefetch_related('batches')[:limit]
            )
            for pit in pos_matches:
                suggestions_data.append(serialize_pos_item_for_billing(pit))
                if clean_q in pit.name.lower():
                    autocomplete_set.add(pit.name)

        for p in matched_products:
            wp = sp_map.get(p.id)
            if not wp and getattr(p, 'parent_product_id', None):
                wp = sp_map.get(p.parent_product_id)
            if not wp and product_variants_map.get(p.id):
                for v in product_variants_map[p.id]:
                    if sp_map.get(v.id):
                        wp = sp_map.get(v.id)
                        break

            # For customers, hide non-LIVE/inactive/expired SKUs, and skip unlisted store items if store_obj present
            if not is_staff and (p.sku_status != 'LIVE' or not p.is_active):
                continue
            if not is_staff and store_obj and (not wp or not wp.is_active or (wp.expiry_date and wp.expiry_date < today)):
                continue

            eligible_products.append(p)
            if len(suggestions_data) >= limit:
                continue

            # Price determination
            selling_price = float(wp.price) if (wp and wp.price and wp.price > 0) else float(p.mrp or 0.00)
            p_mrp = float(p.mrp) if p.mrp else selling_price

            # Stock determination (batched)
            raw_variants = product_variants_map.get(p.id, [])
            if not is_staff and store_obj:
                raw_variants = [
                    v for v in raw_variants
                    if not sp_map.get(v.id) or (sp_map[v.id].is_active and not (sp_map[v.id].expiry_date and sp_map[v.id].expiry_date < today))
                ]
            stock = _resolve_stock(p)
            if stock <= 0 and raw_variants:
                stock = sum(_resolve_stock(v) for v in raw_variants)
            in_stock = stock > 0

            # Image URL
            image_url = None
            if p.image_primary:
                try:
                    image_url = request.build_absolute_uri(p.image_primary.url)
                except Exception as e:
                    logger.warning("Failed building primary image URL for product %s: %s", getattr(p, 'id', 'unknown'), e)
                    image_url = None

            matched_badge = extract_matched_field(p, clean_q)

            variants_list = []
            sorted_variants = sorted(raw_variants, key=lambda v: (_sort_weight(v), v.id))
            for v in sorted_variants:
                v_wp = sp_map.get(v.id)
                if not v_wp and getattr(v, 'parent_product_id', None):
                    v_wp = sp_map.get(v.parent_product_id)
                if not v_wp:
                    v_wp = wp

                if getattr(v, 'parent_product_id', None) and v_wp and v_wp.product_id != v.id:
                    c_price = calculate_child_store_price(v_wp.price, v, getattr(v, 'parent_product', None) or p)
                    v_price = float(c_price or v.mrp or 0.00)
                else:
                    v_price = float(v_wp.price) if (v_wp and v_wp.price and v_wp.price > 0) else float(v.mrp or 0.00)
                v_stock = _resolve_stock(v)
                variants_list.append({
                    'id': v.id,
                    'name': v.name,
                    'net_quantity': float(v.net_quantity or 0),
                    'unit': v.unit,
                    'weight': v.weight,
                    'variant_label': getattr(v, 'variant_label', None) or v.weight or v.name,
                    'mrp': float(v.mrp or v_price),
                    'price': v_price,
                    'store_price': v_price,
                    'sku': v.sku or v.barcode or '',
                    'barcode': v.barcode or '',
                    'in_stock': v_stock > 0,
                    'available_stock': v_stock,
                })

            suggestions_data.append({
                'id': p.id,
                'name': p.name,
                'brand_name': p.brand.name if p.brand else None,
                'category_name': p.category.name if p.category else None,
                'price': selling_price,
                'store_price': selling_price,
                'mrp': p_mrp,
                'image_url': image_url,
                'sku': p.sku or p.barcode or '',
                'barcode': p.barcode or '',
                'weight': p.weight,
                'search_keywords': (p.search_keywords or '') if is_staff else '',
                'sku_status': p.sku_status,
                'available_stock': stock,
                'in_stock': in_stock,
                'is_active_in_store': bool(p.sku_status == 'LIVE' and p.is_active and (wp.is_active if wp else False)),
                'matched_field': matched_badge,
                'has_variants': len(raw_variants) > 0,
                'variants': variants_list,
            })

            # Autocomplete keywords (from Name, Brand, Category, and individual Search Keywords)
            if clean_q in p.name.lower():
                autocomplete_set.add(p.name)
            if p.brand and clean_q in p.brand.name.lower():
                autocomplete_set.add(p.brand.name)
            if p.category and clean_q in p.category.name.lower():
                autocomplete_set.add(p.category.name)
            if p.search_keywords:
                for kw in p.search_keywords.split(','):
                    kw_clean = kw.strip()
                    if kw_clean and clean_q in kw_clean.lower() and len(kw_clean) <= 30:
                        autocomplete_set.add(kw_clean.title())

        # Populate live batch cost_price only for authenticated staff POS search
        if is_staff and suggestions_data:
            from inventory.services import get_pos_cost_map
            returned_prods = []
            selling_prices_map = {}
            prod_lookup = {p.id: p for p in matched_products}
            for item in suggestions_data:
                p_obj = prod_lookup.get(item['id'])
                if p_obj:
                    returned_prods.append(p_obj)
                    selling_prices_map[p_obj.id] = item['price']
                    for v_obj in product_variants_map.get(p_obj.id, []):
                        returned_prods.append(v_obj)
                    for v_dict in item.get('variants') or []:
                        selling_prices_map[v_dict['id']] = v_dict['price']
            cost_map, batches_map = get_pos_cost_map(returned_prods, selling_prices_map, store=store_obj, return_batches=True)
            for item in suggestions_data:
                item['cost_price'] = cost_map.get(item['id'], round(item['price'] * 0.85, 2))
                item['cost_batches'] = batches_map.get(item['id'], [])
                for v_dict in item.get('variants') or []:
                    v_dict['cost_price'] = cost_map.get(v_dict['id'], round(v_dict['price'] * 0.85, 2))
                    v_dict['cost_batches'] = batches_map.get(v_dict['id'], [])

        # Extract distinct categories and brands from eligible products only
        cat_chips = []
        brand_chips = []
        seen_cats = set()
        seen_brands = set()
        for p in eligible_products:
            if p.category and p.category.id not in seen_cats:
                seen_cats.add(p.category.id)
                cat_chips.append({'id': p.category.id, 'name': p.category.name})
            if p.brand and p.brand.id not in seen_brands:
                seen_brands.add(p.brand.id)
                brand_chips.append({'id': p.brand.id, 'name': p.brand.name})

        # Sort autocomplete phrases: starts with clean_q first, then length
        autocomplete_list = sorted(
            list(autocomplete_set),
            key=lambda w: (not w.lower().startswith(clean_q), len(w))
        )[:6]

        result_payload = {
            'query': q,
            'did_you_mean': did_you_mean,
            'suggestions': suggestions_data,
            'autocomplete': autocomplete_list,
            'filter_chips': {
                'categories': cat_chips[:8],
                'brands': brand_chips[:8],
            }
        }

        # Cache customer suggestions in Redis for 60 seconds
        if not for_pos:
            cache.set(cache_key, result_payload, timeout=60)

        return Response(result_payload)

    @action(detail=False, methods=['get'])
    def trending_searches(self, request):
        import re
        from core.utils.stores import resolve_request_store
        if not self._is_staff_user(request.user) and not resolve_request_store(request, exclude_mega_for_customers=True):
            return Response([])
        # Get more queries than we need so we can filter out junk and still have enough
        trending = SearchQuery.objects.order_by('-count', '-last_searched')[:20]
        data = []
        for t in trending:
            # Skip if the query is just numbers or looks like a barcode/bin number (e.g. contains hyphens)
            if not re.match(r'^\d+$', t.query) and '-' not in t.query and 'dmr' not in t.query.lower():
                data.append(t.query.title())
            if len(data) >= 6:
                break
                
        # Fallback to defaults if not enough data
        if not data:
            data = ['Milk', 'Bread', 'Eggs', 'Maggi', 'Onion', 'Cold Drink']
            
        return Response(data)

    @action(detail=False, methods=['get'])
    def recommended(self, request):
        from core.utils.stores import parse_store_id, resolve_request_store
        is_staff = self._is_staff_user(request.user)
        if is_staff:
            store_id = parse_store_id(request.query_params.get('store_id', None))
            if not store_id and request.user.is_authenticated and getattr(request.user, 'store', None):
                store_id = request.user.store.id
        else:
            store_obj = resolve_request_store(request, exclude_mega_for_customers=True)
            if not store_obj:
                return Response([])
            store_id = store_obj.id

        # Base query that respects store isolation and positive selling price
        from ..models import StoreProduct
        from django.utils import timezone
        today = timezone.now().date()
        wp_qs = StoreProduct.objects.filter(
            is_active=True,
            price__gt=0,
            product__sku_status='LIVE',
            product__is_active=True,
            product__is_loose_item=False,
        ).exclude(expiry_date__lt=today)
        if store_id:
            wp_qs = wp_qs.filter(store_id=store_id)
        elif not is_staff:
            wp_qs = wp_qs.exclude(store__store_type='MEGA_STORE')
            
        final_products = []
        exclude_ids = set()
        target_categories = set()
        
        # 1. Start with Manually Recommended Products (max 5)
        manual_wps = list(wp_qs.filter(is_recommended=True).select_related('product')[:5])
        manual_products = [wp.product for wp in manual_wps]
        final_products.extend(manual_products)
        exclude_ids.update([p.id for p in manual_products])

        # 2. Smart Personalization (If User is logged in)
        if request.user.is_authenticated:
            cart_cats, cart_prods = get_user_cart_category_and_product_ids(request.user)
            target_categories.update(cart_cats)
            exclude_ids.update(cart_prods)
                
            wish_cats, wish_prods = get_user_wishlist_category_and_product_ids(request.user)
            target_categories.update(wish_cats)
            exclude_ids.update(wish_prods)
            
            # Cross-Selling Engine: Map complementary categories
            CROSS_SELL_MAP = {
                'bread': ['dairy', 'eggs', 'butter', 'jam'],
                'milk': ['bread', 'eggs', 'cornflakes', 'tea', 'coffee'],
                'snacks': ['cold drinks', 'beverages', 'chips'],
                'vegetables': ['fruits', 'spices', 'oil'],
                'tea': ['biscuits', 'rusk', 'snacks']
            }
            
            # Look for complementary categories
            expanded_categories = set(target_categories)
            if target_categories:
                # We need category names to use the map
                cat_names = Category.objects.filter(id__in=target_categories).values_list('name', flat=True)
                for name in cat_names:
                    name_lower = name.lower()
                    for key, complements in CROSS_SELL_MAP.items():
                        if key in name_lower:
                            comp_cats = Category.objects.filter(name__icontains=complements[0])
                            for c in complements[1:]:
                                comp_cats = comp_cats | Category.objects.filter(name__icontains=c)
                            expanded_categories.update(comp_cats.values_list('id', flat=True))
                            
            if expanded_categories:
                candidate_ids = list(
                    wp_qs.filter(product__category_id__in=expanded_categories)
                    .exclude(product_id__in=exclude_ids)
                    .values_list('product_id', flat=True)[:50]
                )
                sample_ids = random.sample(candidate_ids, min(10, len(candidate_ids)))
                smart_wps = list(wp_qs.filter(product_id__in=sample_ids).select_related('product'))
                smart_products = [wp.product for wp in smart_wps]
                final_products.extend(smart_products)
                exclude_ids.update([p.id for p in smart_products])

        # 3. Filler Products (Efficient random fallback to reach 15 total items)
        needed = 15 - len(final_products)
        if needed > 0:
            filler_ids = list(wp_qs.exclude(product_id__in=exclude_ids).values_list('product_id', flat=True)[:100])
            sample_ids = random.sample(filler_ids, min(needed, len(filler_ids)))
            random_wps = list(wp_qs.filter(product_id__in=sample_ids).select_related('product'))
            random_products = [wp.product for wp in random_wps]
            final_products.extend(random_products)
            
        serializer = self.get_serializer(final_products, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='home-feed')
    def home_feed(self, request):
        """
        Unified High-Speed Storefront Feed:
        Combines banners, categories, collections, recommended, and top categories
        into a single sub-50ms response, fully cached in Redis.
        """
        from django.core.cache import cache
        from core.utils.stores import parse_store_id, resolve_request_store
        is_staff = self._is_staff_user(request.user)
        if is_staff:
            store_id = parse_store_id(request.query_params.get('store_id', None))
            if not store_id and request.user.is_authenticated and getattr(request.user, 'store', None):
                store_id = request.user.store.id
        else:
            store_obj = resolve_request_store(request, exclude_mega_for_customers=True)
            store_id = store_obj.id if store_obj else None

        if not store_id and not is_staff:
            return Response({
                'has_store': False,
                'banners': [],
                'categories': [],
                'collections': [],
                'recommended': [],
                'top_categories': [],
            })

        cache_key = f"storefront_home_feed_{store_id or ('staff_default' if is_staff else 'none')}"
        cached_feed = cache.get(cache_key)
        if cached_feed is not None:
            return Response(cached_feed)

        # 1. Banners
        banners_qs = Banner.objects.filter(is_active=True)
        if store_id:
            banners_qs = banners_qs.filter(Q(store_id=store_id) | Q(store_id__isnull=True))
        elif not is_staff:
            banners_qs = banners_qs.filter(store_id__isnull=True)
        banners_data = BannerSerializer(banners_qs, many=True, context={'request': request}).data

        # 2. Categories (L1 root categories)
        categories_list = list(
            Category.objects.filter(parent__isnull=True)
            .prefetch_related('subcategories')
            .order_by('display_order', 'id')
        )
        categories_data = CategorySerializer(categories_list, many=True, context={'request': request}).data

        # 3. Collections
        collections_qs = Collection.objects.filter(is_active=True)
        if store_id:
            collections_qs = collections_qs.filter(Q(store_id=store_id) | Q(store_id__isnull=True))
        elif not is_staff:
            collections_qs = collections_qs.filter(store_id__isnull=True)
        collections_data = CollectionSerializer(collections_qs, many=True, context={'request': request, '_cached_store_id': store_id}).data

        # 4. Recommended / Bestsellers (top 6 items)
        from ..models import StoreProduct
        from django.utils import timezone
        today = timezone.now().date()
        rec_qs = StoreProduct.objects.filter(
            is_active=True, price__gt=0,
            product__sku_status='LIVE', product__is_active=True,
            product__is_loose_item=False,
            product__parent_product__isnull=True
        ).exclude(expiry_date__lt=today).select_related(
            'product', 'product__category', 'product__category__parent', 'product__brand'
        ).prefetch_related(
            'product__store_products', 'product__inventory', 'product__variants', 'product__gallery_images'
        )
        if store_id:
            rec_qs = rec_qs.filter(store_id=store_id)
        elif not is_staff:
            rec_qs = rec_qs.none()
        
        rec_wps = list(rec_qs.filter(is_recommended=True)[:6])
        if len(rec_wps) < 6:
            filler = list(rec_qs.exclude(id__in=[w.id for w in rec_wps])[:(6 - len(rec_wps))])
            rec_wps.extend(filler)
        
        rec_products = [w.product for w in rec_wps]
        recommended_data = ProductSerializer(rec_products, many=True, context={'request': request, '_cached_store_id': store_id}).data

        # 5. Top 3 Categories with initial products
        top_cats_data = []
        if store_id or is_staff:
            for cat in categories_list[:3]:
                cat_prods = Product.objects.filter(
                    Q(category=cat) | Q(category__parent=cat) | Q(category__parent__parent=cat),
                    sku_status='LIVE', is_active=True, is_loose_item=False, parent_product__isnull=True
                ).select_related('category', 'brand').prefetch_related('store_products', 'inventory', 'variants', 'gallery_images')
                if store_id:
                    cat_prods = cat_prods.filter(
                        store_products__store_id=store_id, store_products__is_active=True, store_products__price__gt=0
                    ).exclude(store_products__store_id=store_id, store_products__expiry_date__lt=today)
                prods = list(cat_prods[:6])
                if prods:
                    top_cats_data.append({
                        'category_id': cat.id,
                        'category_name': cat.name,
                        'products': ProductSerializer(prods, many=True, context={'request': request, '_cached_store_id': store_id}).data
                    })

        feed_payload = {
            'banners': banners_data,
            'categories': categories_data,
            'collections': collections_data,
            'recommended': recommended_data,
            'top_categories': top_cats_data,
        }

        # Cache in Redis for 180 seconds (3 minutes)
        cache.set(cache_key, feed_payload, timeout=180)
        return Response(feed_payload)

