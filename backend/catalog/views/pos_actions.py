import logging
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db.models import Q, F
from ..serializers import ProductSerializer

logger = logging.getLogger(__name__)


class PosCatalogMixin:
    @action(detail=False, methods=['get'])
    def by_barcode(self, request):
        barcode = request.query_params.get('barcode') or request.query_params.get('sku')
        store_id = request.query_params.get('store_id') or (request.user.store_id if request.user.is_authenticated and request.user.store else None)
        
        if not barcode:
            return Response({'error': 'Barcode or SKU is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        from core.utils.stores import resolve_request_store
        store_obj = resolve_request_store(request, explicit_store_id=store_id, exclude_mega_for_customers=True)
        if not self._is_staff_user(request.user) and not store_obj:
            return Response({'error': 'No active online store available.'}, status=status.HTTP_404_NOT_FOUND)
        if store_obj:
            store_id = store_obj.id

        # Support lean PosItem lookup for staff POS terminals/scanners
        if self._is_staff_user(request.user) and store_obj:
            from pos.services import find_pos_item_by_barcode, serialize_pos_item_for_billing
            pos_item = find_pos_item_by_barcode(store_obj, barcode)
            if pos_item:
                return Response(serialize_pos_item_for_billing(pos_item))

        from ..barcode_services import find_product_by_barcode
        product = find_product_by_barcode(barcode)
        if not product or (
            not self._is_staff_user(request.user)
            and (product.sku_status != 'LIVE' or not product.is_active or getattr(product, 'is_loose_item', False))
        ):
            return Response({'error': f'Product with barcode/SKU "{barcode}" not found in Master Catalog. Please register this product in catalog first.'}, status=status.HTTP_404_NOT_FOUND)
            
        from inventory.services import get_available_stock

        stock = get_available_stock(product, store=store_obj)
        has_vars = False
        active_vars = []
        if hasattr(product, 'variants'):
            active_vars = list(product.variants.filter(sku_status='LIVE', is_active=True))
            if active_vars:
                has_vars = True
                var_stock = sum(get_available_stock(v, store=store_obj) for v in active_vars)
                if stock <= 0:
                    stock = var_stock
        
        data = ProductSerializer(product, context={'request': request}).data
        data['available_stock'] = stock
        data['has_variants'] = has_vars
        if self._is_staff_user(request.user) and not has_vars:
            data['variants'] = []
        if has_vars and data.get('variants'):
            data['in_stock'] = stock > 0 or any(v.get('in_stock') for v in data['variants'])
        else:
            data['in_stock'] = stock > 0
        
        from inventory.models import Inventory
        from catalog.pricing_services import resolve_store_product_and_price
        wp, eff_price, is_active_in_store = resolve_store_product_and_price(
            product, store=store_obj, fallback_any_store=(store_obj is None), create_child_if_live=False
        )
        selling_price = float(eff_price or product.mrp or 0.0)
        data['store_price'] = selling_price
        data['price'] = selling_price
        data['mrp'] = float(product.mrp) if product.mrp else selling_price
        data['is_active_in_store'] = bool(
            product.sku_status in ('LIVE', 'POS_ONLY') and product.is_active and is_active_in_store
        )
        data['search_keywords'] = product.search_keywords or ''
        data['sku_status'] = product.sku_status

        # Calculate estimated cost price for authenticated POS staff margin protection checks
        if self._is_staff_user(request.user):
            from inventory.services import get_pos_cost_map
            selling_prices_map = {product.id: selling_price}
            for v_dict in data.get('variants') or []:
                selling_prices_map[v_dict['id']] = v_dict.get('price', 0)
            cost_map, batches_map = get_pos_cost_map([product] + active_vars, selling_prices_map, store=store_obj, return_batches=True)
            data['cost_price'] = cost_map.get(product.id, round(selling_price * 0.85, 2))
            data['cost_batches'] = batches_map.get(product.id, [])
            for v_dict in data.get('variants') or []:
                v_dict['cost_price'] = cost_map.get(v_dict['id'], round(float(v_dict.get('price') or 0) * 0.85, 2))
                v_dict['cost_batches'] = batches_map.get(v_dict['id'], [])
                
        # Suggest bin from existing inventory or past inbound logs in this store
        suggested_bin_code = None
        if store_id:
            inv_with_bin = Inventory.objects.filter(
                product=product, store_id=store_id, bin__isnull=False
            ).order_by('-on_hand', '-id').first()
            if inv_with_bin and inv_with_bin.bin:
                suggested_bin_code = inv_with_bin.bin.barcode
            else:
                from inventory.models import InboundLog
                last_log = InboundLog.objects.filter(
                    product=product, store_id=store_id, bin_location__isnull=False
                ).order_by('-id').first()
                if last_log and last_log.bin_location:
                    suggested_bin_code = last_log.bin_location.barcode
                elif product.parent_product:
                    parent_inv = Inventory.objects.filter(
                        product=product.parent_product, store_id=store_id, bin__isnull=False
                    ).order_by('-on_hand', '-id').first()
                    if parent_inv and parent_inv.bin:
                        suggested_bin_code = parent_inv.bin.barcode
                    else:
                        sibling_inv = Inventory.objects.filter(
                            product__parent_product=product.parent_product, store_id=store_id, bin__isnull=False
                        ).order_by('-on_hand', '-id').first()
                        if sibling_inv and sibling_inv.bin:
                            suggested_bin_code = sibling_inv.bin.barcode

        data['suggested_bin'] = suggested_bin_code

        # Resolve active store batches & distinct printed MRPs (Legal Metrology compliant)
        active_batches_list = []
        distinct_mrps = set()
        if store_id:
            from django.utils import timezone
            today_date = timezone.now().date()
            active_invs = (
                Inventory.objects.filter(
                    product=product, store_id=store_id, batch__isnull=False, on_hand__gt=0
                )
                .filter(Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today_date))
                .select_related('batch')
                .order_by(F('batch__expiry_date').asc(nulls_last=True), F('batch__created_at').asc(nulls_last=True))
            )
            for inv_item in active_invs:
                b = inv_item.batch
                if not b:
                    continue
                b_mrp = float(b.mrp) if b.mrp and b.mrp > 0 else (float(product.mrp) if product.mrp else selling_price)
                distinct_mrps.add(b_mrp)
                active_batches_list.append({
                    'batch_id': b.id,
                    'batch_number': b.batch_number,
                    'mrp': b_mrp,
                    'expiry_date': str(b.expiry_date) if b.expiry_date else None,
                    'on_hand': float(inv_item.on_hand),
                    'available': float(inv_item.available),
                })

            if not active_invs and product.parent_product_id:
                from inventory.services import get_product_weight_ratio
                ratio, parent = get_product_weight_ratio(product)
                parent_invs = (
                    Inventory.objects.filter(
                        product=parent, store_id=store_id, batch__isnull=False, on_hand__gt=0
                    )
                    .filter(Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today_date))
                    .select_related('batch')
                    .order_by(F('batch__expiry_date').asc(nulls_last=True), F('batch__created_at').asc(nulls_last=True))
                )
                for inv_item in parent_invs:
                    b = inv_item.batch
                    if not b:
                        continue
                    parent_m = float(b.mrp) if b.mrp and b.mrp > 0 else (float(parent.mrp) if parent and parent.mrp else 0.0)
                    scaled_b_mrp = round(parent_m * float(ratio), 2) if parent_m > 0 else (float(product.mrp) if product.mrp else selling_price)
                    distinct_mrps.add(scaled_b_mrp)
                    active_batches_list.append({
                        'batch_id': b.id,
                        'batch_number': b.batch_number,
                        'mrp': scaled_b_mrp,
                        'expiry_date': str(b.expiry_date) if b.expiry_date else None,
                        'on_hand': float(inv_item.on_hand),
                        'available': float(inv_item.available),
                    })

        if distinct_mrps:
            sorted_mrps = sorted(list(distinct_mrps))
            data['mrp_list'] = [str(m) for m in sorted_mrps]
            data['has_multiple_mrps'] = len(sorted_mrps) > 1
            if active_batches_list and active_batches_list[0]['mrp'] > 0:
                data['batch_mrp'] = active_batches_list[0]['mrp']
            else:
                data['batch_mrp'] = float(product.mrp) if product.mrp else selling_price
        else:
            def_mrp = float(product.mrp) if product.mrp else selling_price
            data['mrp_list'] = [str(def_mrp)]
            data['has_multiple_mrps'] = False
            data['batch_mrp'] = def_mrp

        data['active_batches'] = active_batches_list
        data['is_food'] = product.is_food
        data['shelf_life_value'] = product.shelf_life_value
        data['shelf_life_unit'] = product.shelf_life_unit or 'months'

        from ..barcode_services import decode_scale_barcode
        scale_info = decode_scale_barcode(barcode)
        if scale_info:
            data['scale_weight'] = scale_info

        return Response(data)

    @action(detail=False, methods=['get'], url_path='pos_catalog')
    def pos_catalog(self, request):
        """
        Lightweight, high-speed product catalog snapshot endpoint for POS offline IndexedDB sync.
        Returns all active store products with barcode, SKU, price, MRP, and variants.
        Restricted to authenticated internal staff so wholesale cost prices are never leaked publicly.
        """
        if not self._is_staff_user(request.user):
            return Response({'error': 'Authentication required for POS catalog.'}, status=status.HTTP_403_FORBIDDEN)
        from core.utils.stores import resolve_authorized_store_id
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        from warehouse.models import Store
        store_obj = Store.objects.filter(id=store_id).first() if store_id else None
        store_id = store_obj.id if store_obj else None

        from catalog.models import Product, StoreProduct
        from django.db.models import Prefetch
        from django.utils import timezone
        from inventory.services import get_pos_cost_map

        qs = (
            StoreProduct.objects.filter(store_id=store_id, is_active=True)
            .select_related('product', 'product__category', 'product__brand', 'product__parent_product')
            .prefetch_related(
                Prefetch(
                    'product__variants',
                    queryset=Product.objects.filter(is_active=True).select_related('parent_product'),
                )
            )
        )

        from catalog.pricing_services import calculate_child_store_price

        qs_list = list(qs)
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

        cost_map, batches_map = get_pos_cost_map(all_prods, selling_prices_map, store=store_obj, return_batches=True)

        products_data = []
        for sp in qs_list:
            prod = sp.product
            if prod.sku_status not in ('LIVE', 'VERIFIED', 'POS_ONLY') or not prod.is_active:
                continue
            variants_data = []
            for v in active_variants_by_prod.get(prod.id, []):
                    v_price = selling_prices_map.get(v.id, float(v.mrp or 0.0))
                    variants_data.append({
                        'id': v.id,
                        'name': v.name,
                        'sku': v.sku or v.barcode,
                        'barcode': v.barcode,
                        'price': v_price,
                        'mrp': float(v.mrp or sp.product.mrp or sp.price or 0.0),
                        'cost_price': cost_map.get(v.id, round(v_price * 0.85, 2)),
                        'cost_batches': batches_map.get(v.id, []),
                        'weight': str(v.weight or ''),
                        'unit': v.unit or 'pcs',
                        'hsn_code': v.hsn_code or prod.hsn_code or '',
                        'gst_rate': float(v.gst_rate if v.gst_rate is not None else (prod.gst_rate or 0.0)),
                    })

            prod_price = float(sp.price or prod.mrp or 0.0)
            products_data.append({
                'id': prod.id,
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

        # Include lean POS-only items from the dedicated pos.PosItem table (O(1) bulk queries)
        if store_obj:
            from pos.models import PosItem
            from pos.services import serialize_pos_items_bulk
            pos_only_items = (
                PosItem.objects.filter(store=store_obj, is_active=True, linked_online_product__isnull=True)
                .select_related('category', 'brand', 'vendor')
            )
            products_data.extend(serialize_pos_items_bulk(pos_only_items))

        return Response({
            'success': True,
            'count': len(products_data),
            'store_id': store_id,
            'total_products': len(products_data),
            'timestamp': timezone.now().isoformat(),
            'products': products_data
        })

