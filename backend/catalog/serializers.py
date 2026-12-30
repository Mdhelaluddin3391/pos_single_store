from rest_framework import serializers
from .models import Category, Product, Collection, Banner, StoreProduct
from inventory.services import get_available_stock

class SubCategorySerializer(serializers.ModelSerializer):
    image_url = serializers.ImageField(source='image', read_only=True)
    subcategories = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ('id', 'name', 'icon', 'image', 'image_url', 'color', 'parent', 'image_aspect_ratio', 'display_order', 'level', 'filter_schema', 'subcategories')
        read_only_fields = ('id',)

    def get_subcategories(self, obj):
        # Bound tree depth to max 3 levels (L1 -> L2 -> L3) to prevent runaway recursion
        current_depth = self.context.get('_cat_depth', 0)
        if current_depth >= 2:
            return []
        next_ctx = dict(self.context)
        next_ctx['_cat_depth'] = current_depth + 1
        subs = sorted(obj.subcategories.all(), key=lambda c: (c.display_order, c.id))
        if not subs:
            return []
        return SubCategorySerializer(subs, many=True, context=next_ctx).data

class CategorySerializer(serializers.ModelSerializer):
    subcategories = serializers.SerializerMethodField()
    image_url = serializers.ImageField(source='image', read_only=True)
    class Meta:
        model = Category
        fields = ('id', 'name', 'image', 'image_url', 'icon', 'color', 'parent', 'image_aspect_ratio', 'display_order', 'level', 'filter_schema', 'subcategories')
        read_only_fields = ('id',)

    def get_subcategories(self, obj):
        next_ctx = dict(self.context)
        next_ctx['_cat_depth'] = 1
        subs = sorted(obj.subcategories.all(), key=lambda c: (c.display_order, c.id))
        return SubCategorySerializer(subs, many=True, context=next_ctx).data

class ProductSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source='category.name', read_only=True)
    brand_name = serializers.CharField(source='brand.name', read_only=True, default=None)
    price = serializers.SerializerMethodField()
    discount = serializers.SerializerMethodField()
    in_stock = serializers.SerializerMethodField()
    image = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()
    gallery_images = serializers.SerializerMethodField()
    weight = serializers.ReadOnlyField()
    variants = serializers.SerializerMethodField()
    
    class Meta:
        model = Product
        # search_keywords is admin-only — never exposed to customers
        # is_food and highlights ARE exposed so frontend can show Highlights section
        exclude = ('search_keywords',)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # For non-food items, strip dietary_preference and fssai_license from highlights
        if not instance.is_food and isinstance(data.get('highlights'), dict):
            data['highlights'] = {
                k: v for k, v in data['highlights'].items()
                if k not in ['dietary_preference', 'fssai_license']
            }
        return data

    def get_image(self, obj):
        img = getattr(obj, 'effective_image', None) or obj.image_primary
        if not img:
            return None
        request = self.context.get('request')
        try:
            return request.build_absolute_uri(img.url) if request else img.url
        except Exception:
            return img.url

    def get_image_url(self, obj):
        return self.get_image(obj)

    def get_gallery_images(self, obj):
        request = self.context.get('request')
        imgs = []
        prim = self.get_image(obj)
        if prim:
            imgs.append(prim)
        for g in obj.gallery_images.all():
            if g.image:
                try:
                    url = request.build_absolute_uri(g.image.url) if request else g.image.url
                except Exception:
                    url = g.image.url
                if url and url not in imgs:
                    imgs.append(url)
        return imgs

    def _get_available_stock_cached(self, product, store_obj):
        if not store_obj:
            return 0
        stock_cache = self.context.setdefault('_stock_cache', {}) if isinstance(getattr(self, 'context', None), dict) else {}
        cache_key = (product.id, store_obj.id)
        if cache_key in stock_cache:
            return stock_cache[cache_key]
        from inventory.services import get_available_stock
        stock = get_available_stock(product, store=store_obj)
        stock_cache[cache_key] = stock
        return stock

    def get_variants(self, obj):
        vg = getattr(obj, 'variant_group', None)
        if vg:
            vg_cache = self.context.setdefault('_variant_group_cache', {}) if isinstance(getattr(self, 'context', None), dict) else {}
            if vg not in vg_cache:
                vg_cache[vg] = list(
                    Product.objects.filter(variant_group=vg, sku_status='LIVE', is_active=True)
                    .select_related('category', 'brand')
                    .prefetch_related('store_products', 'inventory', 'variants', 'gallery_images')
                )
            variants_list = list(vg_cache[vg])
            if len(variants_list) <= 1:
                return []
        else:
            is_staff = self._is_staff_request()
            variants_list = [
                v for v in obj.variants.all()
                if v.sku_status == 'LIVE' and v.is_active and (is_staff or not getattr(v, 'is_loose_item', False))
            ]
            if not variants_list and getattr(obj, 'parent_product_id', None):
                parent = obj.parent_product
                if parent:
                    variants_list = [
                        v for v in parent.variants.all()
                        if v.sku_status == 'LIVE' and v.is_active and (is_staff or not getattr(v, 'is_loose_item', False))
                    ]
                    if parent not in variants_list and parent.sku_status == 'LIVE' and parent.is_active and (is_staff or not getattr(parent, 'is_loose_item', False)):
                        variants_list.append(parent)

        if not variants_list:
            return []

        def _sort_weight(v):
            try:
                qty = float(v.net_quantity or 0)
            except (ValueError, TypeError):
                qty = 0.0
            unit = (v.unit or '').strip().lower()
            if unit in ['kg', 'l', 'ltr', 'liter', 'litre']:
                return qty * 1000.0
            return qty

        variants_list.sort(key=lambda v: (_sort_weight(v), v.id))

        store_obj = self._get_store_obj()
        store_id = self._get_store_id()
        if store_id and not self._is_staff_request():
            from django.utils import timezone
            today = timezone.now().date()
            filtered_vars = []
            for v in variants_list:
                v_wp = self._get_store_product(v)
                if v_wp and (not v_wp.is_active or (v_wp.expiry_date and v_wp.expiry_date < today)):
                    continue
                if v_wp is None and store_id:
                    # Only keep unmapped variant if parent loose commodity is active in this store
                    if getattr(v, 'parent_product_id', None):
                        p_wp = StoreProduct.objects.filter(
                            product_id=v.parent_product_id, store_id=store_id, is_active=True
                        ).exclude(expiry_date__lt=today).first()
                        if not p_wp:
                            continue
                    else:
                        continue
                filtered_vars.append(v)
            variants_list = filtered_vars

        results = []
        for v in variants_list:
            v_price = self.get_price(v)
            v_avail = self._get_available_stock_cached(v, store_obj)
            v_stock = v_avail > 0
            v_discount = self.get_discount(v)
            v_img = self.get_image(v) or self.get_image(obj)
            color_val = (v.highlights or {}).get('color')
            size_val = (v.highlights or {}).get('size')
            pack_val = (v.highlights or {}).get('pack_size')
            if getattr(v, 'variant_label', None):
                v_label = v.variant_label
            elif color_val and size_val:
                v_label = f"{color_val} - {size_val}"
            elif size_val:
                v_label = size_val
            elif color_val:
                v_label = color_val
            elif pack_val:
                v_label = pack_val
            else:
                v_label = v.weight or v.name
            results.append({
                'id': v.id,
                'name': v.name,
                'net_quantity': float(v.net_quantity),
                'unit': v.unit,
                'weight': v.weight,
                'variant_label': v_label,
                'variant_group': getattr(v, 'variant_group', None),
                'variant_type': getattr(v, 'variant_type', None),
                'highlights': v.highlights or {},
                'mrp': float(v.mrp) if v.mrp else 0.0,
                'price': float(v_price) if v_price else float(v.mrp or 0.0),
                'discount': v_discount,
                'in_stock': v_stock,
                'available_stock': v_avail,
                'sku': v.sku or v.barcode,
                'barcode': v.barcode,
                'image': v_img,
                'image_url': v_img,
                'is_veg': getattr(v, 'is_veg', obj.is_veg),
                'is_food': getattr(v, 'is_food', obj.is_food),
                'policy_type': getattr(v, 'policy_type', obj.policy_type),
                'return_window_days': getattr(v, 'return_window_days', obj.return_window_days),
                'is_exchangeable': getattr(v, 'is_exchangeable', obj.is_exchangeable),
            })

        # Ensure 1kg option is visible only if weight commodity (g/kg) and no 1kg/1000g child exists
        unit_lower = (obj.unit or '').strip().lower()
        is_pieces = unit_lower in ['pcs', 'piece', 'pieces', 'unit', 'units', 'pack', 'packs']
        if not is_pieces and unit_lower in ['kg', 'g', 'l', 'ltr', 'liter', 'litre']:
            has_1kg_child = any(_sort_weight(v) >= 1000.0 for v in variants_list)
            if not has_1kg_child and (getattr(obj, 'is_loose_item', False) or _sort_weight(obj) >= 1000.0):
                p_price = self.get_price(obj)
                p_avail = self._get_available_stock_cached(obj, store_obj)
                p_stock = p_avail > 0
                p_discount = self.get_discount(obj)
                p_img = self.get_image(obj)
                results.append({
                    'id': obj.id,
                    'name': f"{obj.name} (1kg)",
                    'net_quantity': float(obj.net_quantity or 1),
                    'unit': obj.unit or 'kg',
                    'weight': obj.weight or '1 kg',
                    'variant_label': obj.weight or '1 kg',
                    'variant_group': getattr(obj, 'variant_group', None),
                    'variant_type': getattr(obj, 'variant_type', None),
                    'highlights': obj.highlights or {},
                    'mrp': float(obj.mrp) if obj.mrp else 0.0,
                    'price': float(p_price) if p_price else float(obj.mrp or 0.0),
                    'discount': p_discount,
                    'in_stock': p_stock,
                    'available_stock': p_avail,
                    'sku': obj.sku or obj.barcode,
                    'barcode': obj.barcode,
                    'image': p_img,
                    'image_url': p_img,
                    'is_veg': obj.is_veg,
                    'is_food': obj.is_food,
                    'policy_type': obj.policy_type,
                    'return_window_days': obj.return_window_days,
                    'is_exchangeable': obj.is_exchangeable,
                })
                results.sort(key=lambda item: (
                    item['net_quantity'] * (1000.0 if (item.get('unit') or '').lower() in ['kg', 'l', 'ltr', 'liter', 'litre'] else 1.0),
                    item['id']
                ))
        return results

    def _is_staff_request(self):
        request = self.context.get('request') if isinstance(getattr(self, 'context', None), dict) else None
        user = getattr(request, 'user', None)
        return bool(
            user and user.is_authenticated and (
                getattr(user, 'role', None) in ['ADMIN', 'CEO', 'MANAGER', 'EMPLOYEE', 'CASHIER']
                or getattr(user, 'is_staff', False)
                or getattr(user, 'is_superuser', False)
            )
        )

    def _get_store_product(self, obj):
        # Check if already cached by a prefetch (set by the view via .prefetch_related)
        if hasattr(obj, '_prefetched_objects_cache') and 'store_products' in obj._prefetched_objects_cache:
            store_id = self._get_store_id()
            if store_id:
                for wp in obj.store_products.all():
                    if str(wp.store_id) == str(store_id):
                        return wp
                if getattr(obj, 'parent_product_id', None):
                    p_cache = self.context.setdefault('_parent_sp_cache', {}) if isinstance(getattr(self, 'context', None), dict) else {}
                    p_key = (obj.parent_product_id, str(store_id))
                    if p_key in p_cache:
                        return p_cache[p_key]
                    p_wp = StoreProduct.objects.filter(
                        product_id=obj.parent_product_id, store_id=store_id
                    ).first()
                    p_cache[p_key] = p_wp
                    return p_wp
                return None
            is_staff = self._is_staff_request()
            for wp in obj.store_products.all():
                if is_staff or getattr(getattr(wp, 'store', None), 'store_type', None) != 'MEGA_STORE':
                    return wp
            if getattr(obj, 'parent_product_id', None):
                p_cache = self.context.setdefault('_parent_sp_cache', {}) if isinstance(getattr(self, 'context', None), dict) else {}
                p_key = (obj.parent_product_id, 'staff' if is_staff else 'cust')
                if p_key in p_cache:
                    return p_cache[p_key]
                p_qs = StoreProduct.objects.filter(product_id=obj.parent_product_id)
                if not is_staff:
                    p_qs = p_qs.exclude(store__store_type='MEGA_STORE')
                parent_wp = p_qs.first()
                p_cache[p_key] = parent_wp
                if parent_wp:
                    return parent_wp
            return None

        # Fallback: use instance-level cache to avoid repeated queries for the same object
        if hasattr(obj, '_cached_wp'):
            return obj._cached_wp

        from catalog.pricing_services import resolve_store_product_and_price
        store_id = self._get_store_id()
        wp, _, _ = resolve_store_product_and_price(
            obj,
            store=store_id,
            fallback_any_store=(store_id is None),
            create_child_if_live=False,
        )

        obj._cached_wp = wp
        return wp

    def _get_store_obj(self):
        if hasattr(self, 'context') and isinstance(self.context, dict) and '_cached_store_obj' in self.context:
            return self.context['_cached_store_obj']
        store_id = self._get_store_id()
        store_obj = None
        if store_id:
            from warehouse.models import Store
            store_obj = Store.objects.filter(id=store_id).first()
        if hasattr(self, 'context') and isinstance(self.context, dict):
            self.context['_cached_store_obj'] = store_obj
        return store_obj

    def _get_total_available_stock(self, obj):
        store_id = self._get_store_id()
        if not store_id:
            return 0
            
        if hasattr(obj, '_cached_total_stock'):
            return obj._cached_total_stock
            
        from inventory.services import get_available_stock
        store_obj = self._get_store_obj()
        total = get_available_stock(obj, store=store_obj) if store_obj else 0
        if total <= 0 and store_obj and hasattr(obj, 'variants') and obj.variants.filter(sku_status='LIVE', is_active=True).exists():
            total = sum(get_available_stock(v, store=store_obj) for v in obj.variants.filter(sku_status='LIVE', is_active=True))
        obj._cached_total_stock = total
        return total

    def _get_store_id(self):
        if hasattr(self, 'context') and isinstance(self.context, dict) and '_cached_store_id' in self.context:
            return self.context['_cached_store_id']
        request = self.context.get('request') if hasattr(self, 'context') and isinstance(self.context, dict) else None
        store_id = None
        if request:
            from core.utils.stores import resolve_request_store
            resolved = resolve_request_store(request, exclude_mega_for_customers=True)
            if resolved:
                store_id = resolved.id
        if not store_id:
            from warehouse.models import Store
            if self._is_staff_request():
                first_wh = Store.objects.filter(is_active=True).first() or Store.objects.first()
            else:
                first_wh = Store.objects.filter(is_active=True, store_type='DARK_STORE').first()
            if first_wh:
                store_id = first_wh.id
        if hasattr(self, 'context') and isinstance(self.context, dict):
            self.context['_cached_store_id'] = store_id
        return store_id

    def get_price(self, obj):
        wp = self._get_store_product(obj)
        if wp and wp.price is not None and wp.price > 0:
            if getattr(obj, 'parent_product_id', None) and wp.product_id != obj.id:
                from catalog.pricing_services import calculate_child_store_price
                c_price = calculate_child_store_price(wp.price, obj, getattr(obj, 'parent_product', None))
                return c_price or obj.mrp or wp.price
            return wp.price
        return obj.mrp or 0.00
        
    def get_in_stock(self, obj):
        wp = self._get_store_product(obj)
        if wp and not wp.is_active:
            return False

        store_id = self._get_store_id()
        if store_id:
            store_obj = self._get_store_obj()
            if store_obj:
                avail = self._get_available_stock_cached(obj, store_obj)
                if avail > 0:
                    return True
                active_vars = [v for v in obj.variants.all() if v.sku_status == 'LIVE' and v.is_active] if hasattr(obj, 'variants') else []
                if active_vars:
                    from inventory.models import Inventory
                    from django.utils import timezone
                    from django.db.models import F, Q
                    today = timezone.now().date()
                    has_bulk = Inventory.objects.filter(
                        product=obj, store=store_obj, on_hand__gt=F('reserved') + F('quarantined')
                    ).filter(
                        Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today)
                    ).exists()
                    if has_bulk:
                        return True
                    return any(self._get_available_stock_cached(v, store_obj) > 0 for v in active_vars)
                return False
            return False
        if not self._is_staff_request():
            return False
        return True

    def get_discount(self, obj):
        wp = self._get_store_product(obj)
        return wp.discount if wp else ""

class BannerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Banner
        fields = '__all__'

class CollectionSerializer(serializers.ModelSerializer):
    products = serializers.SerializerMethodField()
    
    class Meta:
        model = Collection
        fields = '__all__'

    def get_products(self, obj):
        request = self.context.get('request')
        from core.utils.stores import parse_store_id, resolve_request_store
        is_staff = request and request.user.is_authenticated and (
            getattr(request.user, 'role', None) in ['ADMIN', 'CEO', 'MANAGER', 'EMPLOYEE', 'CASHIER']
            or getattr(request.user, 'is_staff', False)
            or getattr(request.user, 'is_superuser', False)
        )
        store_id = self.context.get('_cached_store_id') if isinstance(self.context, dict) else None
        if not store_id and request:
            if is_staff:
                store_id = parse_store_id(request.query_params.get('store_id'))
                if not store_id and getattr(request.user, 'store', None):
                    store_id = request.user.store.id
            else:
                resolved = resolve_request_store(request, exclude_mega_for_customers=True)
                store_id = resolved.id if resolved else None

        qs = obj.products.filter(sku_status='LIVE', is_active=True, is_loose_item=False).select_related(
            'category', 'category__parent', 'brand'
        ).prefetch_related(
            'store_products', 'inventory', 'variants', 'gallery_images'
        )
        if store_id:
            from django.utils import timezone
            from django.db.models import Q
            today = timezone.now().date()
            qs = qs.filter(
                Q(
                    store_products__store_id=store_id,
                    store_products__is_active=True,
                    store_products__price__gt=0,
                ) | Q(
                    variants__store_products__store_id=store_id,
                    variants__store_products__is_active=True,
                    variants__store_products__price__gt=0,
                )
            ).exclude(
                store_products__store_id=store_id,
                store_products__expiry_date__lt=today
            ).distinct()
        elif not is_staff:
            return []

        return ProductSerializer(qs, many=True, context=self.context).data
