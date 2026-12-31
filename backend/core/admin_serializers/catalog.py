from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from django.db.models import Sum, F, Q
from users.models import User
from orders.models import Order, OrderItem, Coupon, PosDiscountTier, CustomerReturnExchange
from orders.discount_utils import apply_order_discount_metrics
from catalog.models import (
    Product,
    StoreProduct,
    Category,
    Collection,
    Brand,
    Banner,
    GS1MasterProduct,
    FMCGProductSection,
    FMCGSourceRecord,
    SKUAuditLog,
)
from warehouse.models import Store, DeliveryZone
from inventory.models import Inventory, InventoryBatch, InboundLog, StockMovement
from delivery.models import RiderProfile, Delivery
from core.models import (
    InboundTransportExpense,
    ExpenseCategory,
    StoreExpense,
    RecurringExpenseProfile,
    MonthlyAccountReconciliation,
    CashBankTransfer,
    StaffPayrollEntry,
)


def get_category_product_counts():
    """
    Returns a dict mapping category_id -> recursive online product count (including all subcategories).
    Runs only 2 fast queries (1 for raw product counts, 1 for category parent relationships).
    """
    from collections import defaultdict
    from django.db.models import Count

    raw_counts = dict(Product.objects.values_list('category_id').annotate(c=Count('id')))
    cats = list(Category.objects.values('id', 'parent_id'))
    children_map = defaultdict(list)
    for c in cats:
        if c['parent_id']:
            children_map[c['parent_id']].append(c['id'])

    total_counts = {}

    def compute_total(cat_id, visited=None):
        if visited is None:
            visited = set()
        if cat_id in total_counts:
            return total_counts[cat_id]
        if cat_id in visited:
            return 0
        visited.add(cat_id)
        tot = raw_counts.get(cat_id, 0)
        for child_id in children_map.get(cat_id, []):
            tot += compute_total(child_id, visited.copy())
        total_counts[cat_id] = tot
        return tot

    for c in cats:
        compute_total(c['id'])
    return total_counts


def get_category_pos_item_counts():
    """Returns recursive PosItem counts per category_id (including subcategories)."""
    from collections import defaultdict
    from django.db.models import Count
    try:
        from pos.models import PosItem
        raw_counts = dict(PosItem.objects.values_list('category_id').annotate(c=Count('id')))
    except Exception:
        return {}
    cats = list(Category.objects.values('id', 'parent_id'))
    children_map = defaultdict(list)
    for c in cats:
        if c['parent_id']:
            children_map[c['parent_id']].append(c['id'])

    total_counts = {}

    def compute_total(cat_id, visited=None):
        if visited is None:
            visited = set()
        if cat_id in total_counts:
            return total_counts[cat_id]
        if cat_id in visited:
            return 0
        visited.add(cat_id)
        tot = raw_counts.get(cat_id, 0)
        for child_id in children_map.get(cat_id, []):
            tot += compute_total(child_id, visited.copy())
        total_counts[cat_id] = tot
        return tot

    for c in cats:
        compute_total(c['id'])
    return total_counts


def get_category_direct_counts():
    """Returns (direct_product_counts, direct_pos_item_counts, direct_subcategory_counts)."""
    from django.db.models import Count
    direct_prods = dict(Product.objects.values_list('category_id').annotate(c=Count('id')))
    direct_subs = dict(Category.objects.exclude(parent__isnull=True).values_list('parent_id').annotate(c=Count('id')))
    try:
        from pos.models import PosItem
        direct_pos = dict(PosItem.objects.values_list('category_id').annotate(c=Count('id')))
    except Exception:
        direct_pos = {}
    return direct_prods, direct_pos, direct_subs


def parse_image_input(val, fallback_name='product_photo.jpg'):
    """
    Safely parses an uploaded image input.
    Accepts:
    - An actual file-like object (with .read() and .seek())
    - A base64 Data URI (e.g. data:image/jpeg;base64,...)
    - A raw base64 string
    Returns ContentFile or UploadedFile, or None if invalid or already a remote URL string.
    """
    import base64
    from django.core.files.base import ContentFile

    if val is None:
        return None
    if hasattr(val, 'read'):
        if hasattr(val, 'seek'):
            try:
                val.seek(0)
            except Exception:
                pass
        return val
    if isinstance(val, str):
        val_str = val.strip()
        if (
            not val_str
            or val_str.startswith('/media/')
            or '/media/' in val_str
            or val_str.startswith(('products/', 'categories/', 'banners/', 'images/', 'brands/', 'stores/'))
            or 'testserver' in val_str
            or '127.0.0.1' in val_str
            or 'localhost' in val_str
        ):
            # Existing local image URL / path, retain without re-downloading
            return None
        if val_str.startswith(('http://', 'https://')):
            # Remote image URL from GS1 or external CDN: safely download and save as ContentFile
            try:
                from catalog.gs1_service import download_image_as_content_file
                return download_image_as_content_file(val_str)
            except Exception:
                return None
        # Base64 data URI format: data:image/jpeg;base64,...
        if val_str.startswith('data:image/') and ';base64,' in val_str:
            try:
                header, imgstr = val_str.split(';base64,', 1)
                ext = header.split(';')[0].split('/')[-1] or 'jpg'
                if ext == 'jpeg': ext = 'jpg'
                return ContentFile(base64.b64decode(imgstr), name=f"{fallback_name.rsplit('.', 1)[0]}.{ext}")
            except Exception:
                return None
        # Raw base64 string
        if len(val_str) > 100:
            try:
                decoded = base64.b64decode(val_str)
                return ContentFile(decoded, name=fallback_name)
            except Exception:
                return None
    return None


class AdminBrandSerializer(serializers.ModelSerializer):
    image = serializers.ImageField(required=False, allow_null=True)
    products_count = serializers.IntegerField(read_only=True, default=0)
    active_products_count = serializers.IntegerField(read_only=True, default=0)
    pos_items_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Brand
        fields = '__all__'

    def to_internal_value(self, data):
        if hasattr(data, '_mutable'):
            data = data.copy()
        elif isinstance(data, dict):
            data = data.copy()

        val = data.get('image')
        parsed = parse_image_input(val, fallback_name=f"brand_{data.get('id') or 'logo'}.jpg")
        if parsed is not None:
            data['image'] = parsed
        elif isinstance(val, str) or val == '':
            data.pop('image', None)

        return super().to_internal_value(data)


class AdminCategorySerializer(serializers.ModelSerializer):
    subcategories = serializers.SerializerMethodField()
    products_count = serializers.SerializerMethodField()
    pos_items_count = serializers.SerializerMethodField()
    direct_products_count = serializers.SerializerMethodField()
    subcategories_count = serializers.SerializerMethodField()
    full_path = serializers.SerializerMethodField()
    image = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        model = Category
        fields = '__all__'

    def get_full_path(self, obj):
        parts = []
        curr = obj
        seen = set()
        while curr and curr.id not in seen:
            seen.add(curr.id)
            parts.append(curr.name)
            curr = curr.parent
        return ' > '.join(reversed(parts))

    def _get_counts_map(self):
        if not hasattr(self, '_cached_counts'):
            ctx_counts = self.context.get('category_product_counts') if hasattr(self, 'context') else None
            self._cached_counts = ctx_counts if ctx_counts is not None else get_category_product_counts()
        return self._cached_counts

    def _get_pos_counts_map(self):
        if not hasattr(self, '_cached_pos_counts'):
            ctx_counts = self.context.get('category_pos_item_counts') if hasattr(self, 'context') else None
            self._cached_pos_counts = ctx_counts if ctx_counts is not None else get_category_pos_item_counts()
        return self._cached_pos_counts

    def _get_direct_maps(self):
        if not hasattr(self, '_cached_direct_maps'):
            ctx_direct = self.context.get('category_direct_counts') if hasattr(self, 'context') else None
            self._cached_direct_maps = ctx_direct if ctx_direct is not None else get_category_direct_counts()
        return self._cached_direct_maps

    def get_products_count(self, obj):
        return self._get_counts_map().get(obj.id, 0)

    def get_pos_items_count(self, obj):
        return self._get_pos_counts_map().get(obj.id, 0)

    def get_direct_products_count(self, obj):
        direct_prods, _, _ = self._get_direct_maps()
        return direct_prods.get(obj.id, 0)

    def get_subcategories_count(self, obj):
        _, _, direct_subs = self._get_direct_maps()
        return direct_subs.get(obj.id, 0)

    def to_internal_value(self, data):
        if hasattr(data, '_mutable'):
            data = data.copy()
        elif isinstance(data, dict):
            data = data.copy()

        # Handle parent as nested object or id
        if isinstance(data.get('parent'), dict):
            data['parent'] = data['parent'].get('id')
        if data.get('parent') in ('', 'null', 'None'):
            data['parent'] = None

        # Drop read-only or nested fields that might be re-submitted
        for ro in ('subcategories', 'products_count', 'pos_items_count', 'direct_products_count', 'subcategories_count', 'full_path'):
            data.pop(ro, None)

        val = data.get('image')
        parsed = parse_image_input(val, fallback_name=f"cat_{data.get('id') or 'photo'}.jpg")
        if parsed is not None:
            data['image'] = parsed
        elif isinstance(val, str) or val == '':
            data.pop('image', None)

        return super().to_internal_value(data)

    def _get_children_map(self):
        if not hasattr(self, '_cached_children_map'):
            by_parent = {}
            for cat in Category.objects.all().order_by('display_order', 'id'):
                if cat.parent_id is not None:
                    by_parent.setdefault(cat.parent_id, []).append(cat)
            self._cached_children_map = by_parent
        return self._cached_children_map

    def _serialize_children(self, parent_obj, depth=0):
        if depth > 2:
            return []
        children = self._get_children_map().get(parent_obj.id, [])
        request = self.context.get('request') if hasattr(self, 'context') else None
        counts = self._get_counts_map()
        pos_counts = self._get_pos_counts_map()
        direct_prods, _, direct_subs = self._get_direct_maps()

        def _get_url(c_img):
            if not c_img:
                return None
            try:
                return request.build_absolute_uri(c_img.url) if request else c_img.url
            except Exception:
                return None

        return [{
            "id": c.id,
            "name": c.name,
            "parent": c.parent_id,
            "level": c.level or ('L2' if depth == 0 else 'L3'),
            "icon": c.icon,
            "image": _get_url(c.image),
            "color": c.color,
            "image_aspect_ratio": c.image_aspect_ratio,
            "display_order": c.display_order,
            "products_count": counts.get(c.id, 0),
            "pos_items_count": pos_counts.get(c.id, 0),
            "direct_products_count": direct_prods.get(c.id, 0),
            "subcategories_count": direct_subs.get(c.id, 0),
            "subcategories": self._serialize_children(c, depth=depth + 1) if depth < 2 else [],
        } for c in children]

    def get_subcategories(self, obj):
        return self._serialize_children(obj, depth=0)


class AdminCollectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Collection
        fields = '__all__'


class AdminBannerSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, allow_null=True)
    image = serializers.ImageField(required=False, allow_null=True)
    
    class Meta:
        model = Banner
        fields = '__all__'

    def to_internal_value(self, data):
        if hasattr(data, '_mutable'):
            data = data.copy()
        elif isinstance(data, dict):
            data = data.copy()

        val = data.get('image')
        parsed = parse_image_input(val, fallback_name=f"banner_{data.get('id') or 'photo'}.jpg")
        if parsed is not None:
            data['image'] = parsed
        elif isinstance(val, str) or val == '':
            data.pop('image', None)

        if 'target_url' in data and not data['target_url']:
            data['target_url'] = ''

        return super().to_internal_value(data)


class AdminProductSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source='category.name', read_only=True)
    brand_name = serializers.CharField(source='brand.name', read_only=True)
    image = serializers.SerializerMethodField(read_only=True)
    image_url = serializers.SerializerMethodField(read_only=True)
    gallery_images = serializers.SerializerMethodField(read_only=True)
    weight = serializers.ReadOnlyField()
    variants = serializers.SerializerMethodField(read_only=True)
    sibling_variants = serializers.SerializerMethodField(read_only=True)
    gs1_details = serializers.SerializerMethodField(read_only=True)
    
    class Meta:
        model = Product
        fields = '__all__'

    def get_gs1_details(self, obj):
        rec = getattr(obj, 'gs1_record', None)
        if not rec and obj.barcode:
            from catalog.models import GS1MasterProduct
            rec = GS1MasterProduct.objects.filter(gtin=obj.barcode).first()
        if rec:
            return {
                'id': rec.id,
                'gtin': rec.gtin,
                'name': rec.name,
                'brand_name': rec.brand_name,
                'category_name': rec.category_name,
                'manufacturer': rec.manufacturer,
                'mrp': float(rec.mrp) if rec.mrp else 0.0,
                'net_quantity': float(rec.net_quantity) if rec.net_quantity else 0.0,
                'unit': rec.unit,
                'is_veg': rec.is_veg,
                'is_food': rec.is_food,
                'fssai_license': rec.fssai_license,
                'hsn_code': rec.hsn_code,
                'country_of_origin': rec.country_of_origin,
                'description': rec.description,
                'ingredients': rec.ingredients,
                'shelf_life_value': rec.shelf_life_value,
                'shelf_life_unit': rec.shelf_life_unit,
                'image_urls': rec.image_urls,
                'source': rec.source,
                'updated_at': rec.updated_at.isoformat() if rec.updated_at else None,
            }
        return None

    def get_gallery_images(self, obj):
        request = self.context.get('request')
        results = []
        for g in obj.gallery_images.all():
            if g.image:
                try:
                    url = request.build_absolute_uri(g.image.url) if request else g.image.url
                except Exception:
                    url = g.image.url
                results.append({
                    'id': g.id,
                    'image': url,
                    'image_url': url,
                    'display_order': g.display_order
                })
        return results

    def get_variants(self, obj):
        if obj.parent_product_id:
            return []
        variants_list = list(obj.variants.all())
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
        result = []
        for v in variants_list:
            color_val = (v.highlights or {}).get('color')
            size_val = (v.highlights or {}).get('size')
            pack_val = (v.highlights or {}).get('pack_size')
            if color_val and size_val:
                v_label = f"{color_val} - {size_val}"
            elif size_val:
                v_label = size_val
            elif color_val:
                v_label = color_val
            elif pack_val:
                v_label = pack_val
            else:
                v_label = v.weight or v.name

            result.append({
                'id': v.id,
                'name': v.name,
                'net_quantity': float(v.net_quantity or 1),
                'unit': v.unit,
                'weight': v.weight,
                'variant_label': v_label,
                'highlights': v.highlights or {},
                'mrp': float(v.mrp or 0.0),
                'sku': v.sku or v.barcode,
                'barcode': v.barcode,
                'is_active': v.is_active,
                'is_parent': False,
                'image': self.get_image(v),
                'image_url': self.get_image(v),
            })

        unit_lower = (obj.unit or '').strip().lower()
        is_pieces = unit_lower in ['pcs', 'piece', 'pieces', 'unit', 'units', 'pack', 'packs']
        if not is_pieces and unit_lower in ['kg', 'g', 'l', 'ltr', 'liter', 'litre']:
            has_1kg_child = any(_sort_weight(v) >= 1000.0 for v in variants_list)
            if not has_1kg_child and (getattr(obj, 'is_loose_item', False) or _sort_weight(obj) >= 1000.0):
                result.append({
                    'id': obj.id,
                    'name': f"{obj.name} (1kg)",
                    'net_quantity': float(obj.net_quantity or 1),
                    'unit': obj.unit or 'kg',
                    'weight': obj.weight or '1 kg',
                    'variant_label': obj.weight or '1 kg',
                    'highlights': obj.highlights or {},
                    'mrp': float(obj.mrp or 0.0),
                    'sku': obj.sku or obj.barcode,
                    'barcode': obj.barcode,
                    'is_active': obj.is_active,
                    'is_parent': True,
                    'image': self.get_image(obj),
                    'image_url': self.get_image(obj),
                })
                result.sort(key=lambda item: (
                    item['net_quantity'] * (1000.0 if (item.get('unit') or '').lower() in ['kg', 'l', 'ltr', 'liter', 'litre'] else 1.0),
                    item['id']
                ))

        return result

    def get_sibling_variants(self, obj):
        if not getattr(obj, 'variant_group', None):
            return []
        from django.db.models import Q
        siblings = Product.objects.filter(variant_group=obj.variant_group).exclude(id=obj.id).order_by('id')
        request = self.context.get('request')
        res = []
        for s in siblings:
            img = getattr(s, 'effective_image', None) or s.image_primary
            img_url = None
            if img:
                try:
                    img_url = request.build_absolute_uri(img.url) if request else img.url
                except Exception:
                    img_url = img.url
            res.append({
                'id': s.id,
                'name': s.name,
                'sku': s.sku or s.barcode,
                'barcode': s.barcode,
                'variant_label': s.variant_label or s.weight or s.name,
                'variant_type': s.variant_type,
                'mrp': float(s.mrp or 0.0),
                'is_active': s.is_active,
                'image': img_url,
            })
        return res

    def get_image(self, obj):
        request = self.context.get('request')
        img = getattr(obj, 'effective_image', None) or obj.image_primary
        if img:
            try:
                return request.build_absolute_uri(img.url) if request else img.url
            except Exception:
                return img.url
        return None

    def get_image_url(self, obj):
        return self.get_image(obj)

    def to_internal_value(self, data):
        import json as _json

        # If data is a QueryDict (from multipart/form-data), convert it to a standard Python dict
        # so JSON fields (tags, highlights, nutrition_facts, variant_attributes) are not mangled
        # into nested lists or single-quoted invalid JSON strings by QueryDict.__setitem__.
        if hasattr(data, 'dict'):
            data = data.dict()
        elif hasattr(data, '_mutable'):
            data = dict(data.items())
        elif isinstance(data, dict):
            data = data.copy()

        # Parse JSON fields if passed as JSON strings from frontend FormData
        for json_field in ('tags', 'highlights', 'nutrition_facts', 'variant_attributes'):
            if json_field in data:
                raw_val = data.get(json_field)
                if isinstance(raw_val, str) and raw_val.strip():
                    try:
                        data[json_field] = _json.loads(raw_val)
                    except Exception:
                        if json_field == 'tags':
                            data[json_field] = [t.strip() for t in raw_val.split(',') if t.strip()]
                elif raw_val is None:
                    data[json_field] = [] if json_field == 'tags' else {}

        if data.get('shelf_life_value') == '':
            data['shelf_life_value'] = None
        if data.get('expiry_alert_value') == '':
            data['expiry_alert_value'] = None
        if data.get('max_order_quantity') == '':
            data['max_order_quantity'] = None
        if data.get('return_window_days') == '':
            data['return_window_days'] = 0

        # Resolve FMCG Master link via fmcg_product_id, gs1_record, gtin/gs1_gtin, or matching barcode/sku
        if 'fmcg_product_id' in data:
            fmcg_id = data.pop('fmcg_product_id')
            if fmcg_id not in (None, '') and not data.get('gs1_record'):
                data['gs1_record'] = fmcg_id

        explicit_gtin = str(data.pop('gs1_gtin', None) or data.pop('gtin', None) or '').strip()

        self._allow_duplicate_fmcg_sku = str(data.pop('allow_duplicate_fmcg_sku', '')).lower() in ('true', '1', 'yes')
        indep_raw = data.pop('independent_copy', None)
        unlink_raw = data.pop('unlink_fmcg', None)
        self._independent_copy = str(indep_raw if indep_raw is not None else (unlink_raw or '')).lower() in ('true', '1', 'yes')
        if self._independent_copy:
            data.pop('gs1_record', None)

        # Capture store-level retail/inventory overrides without mutating Product fields
        retail_keys = ('purchase_price', 'selling_price', 'stock_unit', 'reorder_level', 'store_id', 'initial_stock', 'warehouse_id')
        self._retail_store_payload = {}
        for rk in retail_keys:
            if rk in data:
                self._retail_store_payload[rk] = data.pop(rk)

        # Hydrate full SKU details automatically when creating from an FMCG Master / GTIN (NO SKU- prefix)
        linked_gs1_id = data.get('gs1_record') or (self.instance.gs1_record_id if self.instance else None)
        if not self.instance:
            linked_master = None
            if linked_gs1_id:
                linked_master = GS1MasterProduct.objects.prefetch_related('sections').filter(id=linked_gs1_id).first()
            elif explicit_gtin:
                linked_master = GS1MasterProduct.objects.prefetch_related('sections').filter(gtin=explicit_gtin).first()
                if not linked_master:
                    raise serializers.ValidationError({
                        'gtin': f"FMCG Master record not found for GTIN '{explicit_gtin}'."
                    })
                if linked_master and not self._independent_copy:
                    data['gs1_record'] = linked_master.id
            else:
                for cand_code in (data.get('barcode'), data.get('sku')):
                    clean_code = str(cand_code or '').strip()
                    if clean_code:
                        linked_master = GS1MasterProduct.objects.prefetch_related('sections').filter(gtin=clean_code).first()
                        if linked_master:
                            if not self._independent_copy:
                                data['gs1_record'] = linked_master.id
                            break

            if linked_master:
                from catalog.gs1_service import extract_sku_defaults_from_fmcg
                import json as _json
                defaults = extract_sku_defaults_from_fmcg(linked_master)

                if not str(data.get('barcode') or '').strip():
                    data['barcode'] = linked_master.gtin
                if not str(data.get('sku') or '').strip():
                    data['sku'] = linked_master.gtin
                if not str(data.get('name') or '').strip():
                    data['name'] = defaults.get('name') or linked_master.name
                if data.get('description') in (None, ''):
                    data['description'] = defaults.get('description', '')
                if data.get('mrp') in (None, ''):
                    data['mrp'] = defaults.get('mrp_str', '0.00')
                if data.get('net_quantity') in (None, ''):
                    data['net_quantity'] = defaults.get('net_quantity_str', '1.00')
                if not str(data.get('unit') or '').strip():
                    data['unit'] = defaults.get('unit') or 'pcs'
                if 'is_veg' not in data and linked_master.is_veg is not None:
                    data['is_veg'] = linked_master.is_veg
                if 'is_food' not in data and linked_master.is_food is not None:
                    data['is_food'] = linked_master.is_food
                if not str(data.get('fssai_license') or '').strip() and defaults.get('fssai_license'):
                    data['fssai_license'] = defaults['fssai_license']
                if not str(data.get('hsn_code') or '').strip() and defaults.get('hsn_code'):
                    data['hsn_code'] = defaults['hsn_code']
                if not str(data.get('country_of_origin') or '').strip() and defaults.get('country_of_origin'):
                    data['country_of_origin'] = defaults['country_of_origin']
                if not data.get('brand') and not data.get('brand_name') and defaults.get('brand_name'):
                    data['brand_name'] = defaults['brand_name']
                if data.get('shelf_life_value') in (None, '') and defaults.get('shelf_life_value') is not None:
                    data['shelf_life_value'] = defaults['shelf_life_value']
                if not str(data.get('shelf_life_unit') or '').strip() and defaults.get('shelf_life_unit'):
                    data['shelf_life_unit'] = defaults['shelf_life_unit']
                if not str(data.get('allergens') or '').strip() and defaults.get('allergens'):
                    data['allergens'] = defaults['allergens']
                if not str(data.get('variant_label') or '').strip() and defaults.get('variant_label'):
                    data['variant_label'] = defaults['variant_label']
                if not str(data.get('search_keywords') or '').strip() and defaults.get('search_keywords'):
                    data['search_keywords'] = defaults['search_keywords']

                # Merge default FMCG nutrition_facts if caller did not supply any
                if defaults.get('nutrition_facts'):
                    raw_nf = data.get('nutrition_facts')
                    parsed_nf = {}
                    if isinstance(raw_nf, dict):
                        parsed_nf = raw_nf
                    elif isinstance(raw_nf, str) and raw_nf.strip():
                        try:
                            cand_nf = _json.loads(raw_nf)
                            if isinstance(cand_nf, dict):
                                parsed_nf = cand_nf
                        except Exception:
                            parsed_nf = {}
                    if not parsed_nf:
                        data['nutrition_facts'] = defaults['nutrition_facts']

                # Merge default FMCG highlights without overwriting user-supplied keys
                if defaults.get('highlights'):
                    raw_hl = data.get('highlights')
                    parsed_hl = {}
                    if isinstance(raw_hl, dict):
                        parsed_hl = dict(raw_hl)
                    elif isinstance(raw_hl, str) and raw_hl.strip():
                        try:
                            cand_hl = _json.loads(raw_hl)
                            if isinstance(cand_hl, dict):
                                parsed_hl = dict(cand_hl)
                        except Exception:
                            parsed_hl = {}
                    merged_hl = dict(defaults['highlights'])
                    merged_hl.update({k: v for k, v in parsed_hl.items() if v not in (None, '')})
                    data['highlights'] = merged_hl

        # Handle nested category dictionary, category_id, or fallback to existing category on PUT
        # NOTE: Never auto-create Store Categories here; only existing Category IDs are valid.
        if isinstance(data.get('category'), dict):
            data['category'] = data['category'].get('id')
        elif 'category_id' in data and not data.get('category'):
            data['category'] = data.get('category_id')
        elif self.instance and not data.get('category'):
            data['category'] = self.instance.category_id
        data.pop('category_id', None)

        # Handle brand: ID, nested dict, text string name, or brand_name field
        raw_brand = data.get('brand') or data.get('brand_name') or data.get('brand_id')
        if raw_brand:
            if isinstance(raw_brand, dict):
                data['brand'] = raw_brand.get('id')
            elif isinstance(raw_brand, str):
                cleaned_brand = raw_brand.strip()
                if cleaned_brand.isdigit():
                    data['brand'] = int(cleaned_brand)
                elif cleaned_brand:
                    # Automatically find or create the Brand by name with zero manual pre-entry!
                    brand_obj, _ = Brand.objects.get_or_create(name=cleaned_brand)
                    data['brand'] = brand_obj.id
                else:
                    data['brand'] = None
            else:
                data['brand'] = raw_brand
        elif self.instance and 'brand' not in data and self.instance.brand_id:
            data['brand'] = self.instance.brand_id

        # Pop read-only and computed fields that may be roundtripped on PUT/PATCH
        for ro_field in [
            'category_name', 'brand_name', 'gallery_images', 'variants', 'sibling_variants', 'effective_image',
            'stock_details', 'pricing_details', 'ratings_summary', 'gs1_data',
            'fmcg_master', 'workflow', 'store_pricing', 'audit_logs', 'inventory_summary',
            'submitted_by', 'submitted_at', 'verified_by', 'verified_at',
            'published_by', 'published_at', 'archived_at',
            'created_at', 'updated_at', 'id'
        ]:
            data.pop(ro_field, None)

        # Check for image file or base64 across common alias keys
        uploaded_file = None
        for key in ['image_primary', 'image', 'image_url', 'image_base64', 'file', 'photo']:
            val = data.get(key)
            parsed = parse_image_input(val, fallback_name=f"product_{data.get('barcode') or data.get('id') or 'photo'}.jpg")
            if parsed is not None:
                uploaded_file = parsed
                break

        # Remove alias/virtual fields so DRF only processes the model field image_primary
        for key in ['image', 'image_url', 'image_base64', 'file', 'photo']:
            data.pop(key, None)

        # Check crop_anchor (center, top, bottom, left, right, fit)
        crop_anchor = data.get('crop_anchor') or data.get('crop_mode') or 'center'
        self._crop_anchor = crop_anchor
        data.pop('crop_anchor', None)
        data.pop('crop_mode', None)

        is_rec = data.get('is_recommended')
        if is_rec is not None:
            self._is_recommended = str(is_rec).lower() in ['true', '1', 'yes']
            data.pop('is_recommended', None)

        if uploaded_file is not None:
            data['image_primary'] = uploaded_file
        else:
            # If image_primary is a string (e.g. existing URL or empty string), pop it so DRF doesn't error
            val = data.get('image_primary')
            if isinstance(val, str) or val == '':
                data.pop('image_primary', None)

        return super().to_internal_value(data)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        is_privileged = bool(
            user
            and getattr(user, 'is_authenticated', False)
            and (getattr(user, 'is_superuser', False) or getattr(user, 'role', '') in ('ADMIN', 'CEO'))
        )

        # Enforce strict RBAC on SKU publishing/verification transitions via PATCH/POST
        target_status = attrs.get('sku_status')
        target_active = attrs.get('is_active')
        privileged_statuses = {'VERIFIED', 'LIVE', 'REJECTED', 'ARCHIVED'}
        if not is_privileged:
            if target_status in privileged_statuses and (not self.instance or target_status != self.instance.sku_status):
                raise PermissionDenied("Only ADMIN or CEO users may verify, publish, reject, or archive SKUs.")
            if target_active is True and (not self.instance or not self.instance.is_active):
                raise PermissionDenied("Only ADMIN or CEO users may activate a live SKU.")

        # Ensure non-LIVE SKUs are never marked is_active=True directly
        effective_status = target_status or (self.instance.sku_status if self.instance else 'DRAFT')
        if target_active is True and effective_status != 'LIVE':
            raise serializers.ValidationError({
                'is_active': f"A SKU cannot be active while status is '{effective_status}'. Publish the SKU to LIVE first."
            })

        # Guard against duplicate standalone retail SKUs linked to the same FMCG Master record
        if not self.instance:
            gs1_rec = attrs.get('gs1_record')
            parent_prod = attrs.get('parent_product')
            if gs1_rec and not parent_prod and not getattr(self, '_allow_duplicate_fmcg_sku', False):
                existing = Product.objects.filter(gs1_record=gs1_rec, parent_product__isnull=True).first()
                if existing:
                    raise serializers.ValidationError({
                        'fmcg_product_id': (
                            f"A standalone retail SKU (#{existing.id}: {existing.name}) is already registered for "
                            f"FMCG Master #{gs1_rec.id} ({gs1_rec.gtin})."
                        )
                    })

        return attrs

    def create(self, validated_data):
        substitutes_data = validated_data.pop('substitutes', None)
        if getattr(self, '_independent_copy', False):
            validated_data.pop('gs1_record', None)
        elif not validated_data.get('gs1_record') and validated_data.get('barcode'):
            gs1_match = GS1MasterProduct.objects.filter(gtin=str(validated_data['barcode']).strip()).first()
            if gs1_match:
                validated_data['gs1_record'] = gs1_match
        # New SKUs always start in non-live DRAFT state unless explicitly allowed (default is DRAFT / False)
        validated_data.setdefault('sku_status', 'DRAFT')
        if validated_data['sku_status'] != 'LIVE':
            validated_data['is_active'] = False
        instance = self.Meta.model(**validated_data)
        instance._crop_anchor = getattr(self, '_crop_anchor', 'center') or 'center'
        instance.save()
        if substitutes_data is not None:
            instance.substitutes.set(substitutes_data)
        if hasattr(self, '_is_recommended'):
            from catalog.models import StoreProduct
            StoreProduct.objects.filter(product=instance).update(is_recommended=self._is_recommended)
        return instance

    def update(self, instance, validated_data):
        instance._crop_anchor = getattr(self, '_crop_anchor', 'center') or 'center'
        res = super().update(instance, validated_data)
        if hasattr(self, '_is_recommended'):
            from catalog.models import StoreProduct
            StoreProduct.objects.filter(product=instance).update(is_recommended=self._is_recommended)
        return res

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        request = self.context.get('request')
        img_url = None
        img_target = getattr(instance, 'effective_image', None) or instance.image_primary
        if img_target:
            try:
                img_url = request.build_absolute_uri(img_target.url) if request else img_target.url
            except Exception:
                img_url = img_target.url
        ret['image'] = img_url
        ret['image_url'] = img_url
        ret['image_primary'] = img_url
        ret['is_recommended'] = instance.store_products.filter(is_recommended=True).exists()
        return ret

    @staticmethod
    def _parse_json_dict_field(value, field_label):
        import json
        if value in ('', None):
            return {}
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                if isinstance(parsed, dict):
                    return parsed
                raise serializers.ValidationError(f"{field_label} must be a JSON object.")
            except (json.JSONDecodeError, TypeError) as exc:
                raise serializers.ValidationError(f"Invalid JSON in {field_label}: {exc}") from exc
        if isinstance(value, dict):
            return value
        raise serializers.ValidationError(f"{field_label} must be a JSON object.")

    def validate_highlights(self, value):
        """
        When sent via multipart/form-data, highlights arrives as a JSON string.
        Parse it into a dict. If already a dict (JSON content-type), pass through.
        """
        return self._parse_json_dict_field(value, 'highlights')

    def validate_nutrition_facts(self, value):
        return self._parse_json_dict_field(value, 'nutrition_facts')

    def validate_variant_attributes(self, value):
        return self._parse_json_dict_field(value, 'variant_attributes')


class AdminFMCGMasterSerializer(serializers.ModelSerializer):
    linked_skus_count = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = GS1MasterProduct
        fields = '__all__'

    def get_linked_skus_count(self, obj):
        from django.db.models import Q
        return Product.objects.filter(Q(gs1_record=obj) | Q(barcode=obj.gtin) | Q(sku=obj.gtin)).count()


class AdminFMCGProductSectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = FMCGProductSection
        fields = [
            'id', 'section_key', 'section_name', 'section_order',
            'section_data', 'data_source', 'field_sources', 'updated_at',
        ]


class AdminFMCGSourceRecordSerializer(serializers.ModelSerializer):
    imported_by_name = serializers.SerializerMethodField()

    class Meta:
        model = FMCGSourceRecord
        fields = [
            'id', 'source_name', 'source_gtin', 'raw_response',
            'imported_at', 'source_updated_at', 'import_status',
            'diff_summary', 'imported_by', 'imported_by_name',
        ]

    def get_imported_by_name(self, obj):
        u = getattr(obj, 'imported_by', None)
        return (u.name or u.phone) if u else 'System'


class AdminSKUAuditLogSerializer(serializers.ModelSerializer):
    performed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = SKUAuditLog
        fields = [
            'id', 'action', 'from_status', 'to_status',
            'performed_by', 'performed_by_name', 'notes', 'metadata', 'created_at',
        ]

    def get_performed_by_name(self, obj):
        u = getattr(obj, 'performed_by', None)
        return (u.name or u.phone) if u else 'System'


class AdminFMCGMasterDetailSerializer(serializers.ModelSerializer):
    """Complete Smart-Consumer style FMCG Master serializer with dynamic sections & source history."""
    sections = serializers.SerializerMethodField()
    source_records_count = serializers.SerializerMethodField()
    latest_import = serializers.SerializerMethodField()
    linked_sku_count = serializers.SerializerMethodField()
    linked_skus = serializers.SerializerMethodField()
    sku_prefill = serializers.SerializerMethodField()
    mrp = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        required=False,
        allow_null=True,
        coerce_to_string=False,
    )
    net_quantity = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        required=False,
        allow_null=True,
        coerce_to_string=False,
    )

    class Meta:
        model = GS1MasterProduct
        fields = [
            'id', 'gtin', 'name', 'brand_name', 'category_name',
            'gs1_category', 'gs1_subcategory', 'manufacturer', 'packaging_type',
            'mrp', 'net_quantity', 'unit', 'is_veg', 'is_food',
            'fssai_license', 'hsn_code', 'country_of_origin',
            'description', 'ingredients', 'shelf_life_value', 'shelf_life_unit',
            'product_url', 'primary_image', 'image_urls', 'raw_data',
            'source', 'source_verification_status', 'field_sources', 'last_synced_at',
            'sections', 'source_records_count', 'latest_import',
            'linked_sku_count', 'linked_skus', 'sku_prefill', 'created_at', 'updated_at',
        ]

    def to_internal_value(self, data):
        if isinstance(data, dict):
            mutable = dict(data)
            for num_key in ('mrp', 'net_quantity', 'shelf_life_value'):
                if mutable.get(num_key) == '':
                    mutable[num_key] = None
            data = mutable
        return super().to_internal_value(data)

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        for num_key in ('mrp', 'net_quantity'):
            if rep.get(num_key) is not None:
                rep[num_key] = float(rep[num_key])
        return rep

    def get_sections(self, obj):
        non_empty = [s for s in obj.sections.all().order_by('section_order', 'id') if s.section_data]
        return AdminFMCGProductSectionSerializer(non_empty, many=True).data

    def get_source_records_count(self, obj):
        return obj.source_records.count()

    def get_latest_import(self, obj):
        rec = obj.source_records.first()
        if not rec:
            return None
        return {
            'id': rec.id,
            'source_name': rec.source_name,
            'import_status': rec.import_status,
            'imported_at': rec.imported_at,
            'diff_summary': rec.diff_summary,
        }

    def get_linked_sku_count(self, obj):
        from django.db.models import Q
        return Product.objects.filter(Q(gs1_record=obj) | Q(barcode=obj.gtin) | Q(sku=obj.gtin)).count()

    def get_linked_skus(self, obj):
        from django.db.models import Q
        qs = Product.objects.select_related('category', 'brand').filter(
            Q(gs1_record=obj) | Q(barcode=obj.gtin) | Q(sku=obj.gtin)
        ).order_by('id')
        return [
            {
                'id': p.id,
                'name': p.name,
                'sku': p.sku or p.barcode,
                'barcode': p.barcode,
                'category_id': p.category_id,
                'category_name': p.category.name if p.category else None,
                'parent_product_id': p.parent_product_id,
                'is_standalone': p.parent_product_id is None,
                'sku_status': p.sku_status,
                'is_active': p.is_active,
                'mrp': float(p.mrp or 0),
            }
            for p in qs
        ]

    def get_sku_prefill(self, obj):
        from catalog.gs1_service import extract_sku_defaults_from_fmcg
        return extract_sku_defaults_from_fmcg(obj)


class AdminProductWorkflowSerializer(AdminProductSerializer):
    """Retail SKU serializer exposing linked FMCG Master reference sections, store pricing, & 6-state audit workflow."""
    fmcg_product_id = serializers.IntegerField(source='gs1_record_id', read_only=True)
    fmcg_master = serializers.SerializerMethodField()
    workflow = serializers.SerializerMethodField()
    store_pricing = serializers.SerializerMethodField()
    audit_logs = serializers.SerializerMethodField()
    inventory_summary = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = '__all__'

    def _resolve_master(self, obj):
        if getattr(obj, 'gs1_record', None):
            return obj.gs1_record
        if getattr(obj, 'barcode', None):
            return GS1MasterProduct.objects.prefetch_related('sections').filter(gtin=obj.barcode).first()
        return None

    def get_fmcg_master(self, obj):
        master = self._resolve_master(obj)
        if not master:
            return None
        from catalog.gs1_service import serialize_fmcg_sections
        return {
            'id': master.id,
            'gtin': master.gtin,
            'name': master.name,
            'brand_name': master.brand_name,
            'gs1_category': master.gs1_category or master.category_name,
            'gs1_subcategory': master.gs1_subcategory,
            'manufacturer': master.manufacturer,
            'packaging_type': master.packaging_type,
            'mrp': float(master.mrp) if master.mrp is not None else None,
            'net_quantity': float(master.net_quantity) if master.net_quantity is not None else None,
            'unit': master.unit,
            'is_veg': master.is_veg,
            'is_food': master.is_food,
            'fssai_license': master.fssai_license,
            'hsn_code': master.hsn_code,
            'country_of_origin': master.country_of_origin,
            'description': master.description,
            'ingredients': master.ingredients,
            'product_url': master.product_url,
            'primary_image': master.primary_image,
            'image_urls': master.image_urls or [],
            'source': master.source,
            'source_verification_status': master.source_verification_status,
            'sections': serialize_fmcg_sections(master),
        }

    def get_gs1_data(self, obj):
        return self.get_fmcg_master(obj)

    def get_workflow(self, obj):
        def _uname(u):
            return (u.name or u.phone) if u else None
        return {
            'sku_status': obj.sku_status,
            'is_active': obj.is_active,
            'submitted_by': obj.submitted_by_id,
            'submitted_by_name': _uname(obj.submitted_by),
            'submitted_at': obj.submitted_at,
            'verified_by': obj.verified_by_id,
            'verified_by_name': _uname(obj.verified_by),
            'verified_at': obj.verified_at,
            'published_by': obj.published_by_id,
            'published_by_name': _uname(obj.published_by),
            'published_at': obj.published_at,
            'rejection_reason': obj.rejection_reason,
            'archived_at': obj.archived_at,
        }

    def get_store_pricing(self, obj):
        rows = obj.store_products.select_related('store').all().order_by('store_id')
        return [
            {
                'id': sp.id,
                'store_id': sp.store_id,
                'store_name': sp.store.name if sp.store else None,
                'purchase_price': float(sp.purchase_price) if sp.purchase_price is not None else None,
                'price': float(sp.price or 0),
                'discount': sp.discount or '',
                'stock_unit': sp.stock_unit or '',
                'reorder_level': sp.reorder_level,
                'is_active': sp.is_active,
                'is_recommended': sp.is_recommended,
            }
            for sp in rows
        ]

    def get_audit_logs(self, obj):
        logs = obj.audit_logs.select_related('performed_by').all()[:20]
        return AdminSKUAuditLogSerializer(logs, many=True).data

    def get_inventory_summary(self, obj):
        from decimal import Decimal
        try:
            inv_rows = obj.inventory.select_related('bin', 'store').all()
            total_on_hand = Decimal('0.000')
            total_reserved = Decimal('0.000')
            total_available = Decimal('0.000')
            bins = set()
            stores_breakdown = []

            for inv in inv_rows:
                oh = inv.on_hand or Decimal('0.000')
                res = inv.reserved or Decimal('0.000')
                quar = inv.quarantined or Decimal('0.000')
                avail = max(Decimal('0.000'), oh - res - quar)
                total_on_hand += oh
                total_reserved += res
                total_available += avail
                if inv.bin and inv.bin.barcode:
                    bins.add(inv.bin.barcode)
                if inv.store:
                    stores_breakdown.append({
                        'store_id': inv.store.id,
                        'store_name': inv.store.name,
                        'on_hand': float(oh),
                        'available': float(avail),
                        'bin': inv.bin.barcode if inv.bin else None,
                    })

            batch_count = obj.batches.count() if hasattr(obj, 'batches') else 0

            return {
                'total_on_hand': float(total_on_hand),
                'total_reserved': float(total_reserved),
                'total_available': float(total_available),
                'bins': sorted(list(bins)),
                'total_batches': batch_count,
                'stores': stores_breakdown,
            }
        except Exception:
            return {
                'total_on_hand': 0.0,
                'total_reserved': 0.0,
                'total_available': 0.0,
                'bins': [],
                'total_batches': 0,
                'stores': [],
            }
