import re
from collections import defaultdict
from decimal import Decimal
from django.db.models import Q
from .models import Product, StoreProduct
from inventory.services import get_available_stock, get_pos_cost_map
from catalog.pricing_services import calculate_child_store_price

def normalize_barcode(raw_code):
    """
    Cleans raw barcode string from physical scanners or camera readers,
    stripping whitespace, control chars, and newlines.
    """
    if not raw_code:
        return ''
    return re.sub(r'[\r\n\t\x00-\x1f\x7f-\x9f\s]', '', str(raw_code)).strip()

def get_barcode_candidates(clean_code):
    """
    Generates barcode permutations to resolve:
    - Stripped leading zeros (e.g. 08901063012578 -> 8901063012578)
    - Padded leading zeros for standard barcode formats (8, 12, 13, 14 digits)
    - Loose commodity pack suffixes (-50G, _1KG)
    """
    if not clean_code:
        return []
    candidates = [clean_code]
    
    # 1. Stripped leading zeros
    if clean_code.startswith('0'):
        no_zero = clean_code.lstrip('0')
        if no_zero and no_zero not in candidates:
            candidates.append(no_zero)
            
    # 2. Padded leading zeros (handles UPC-A 12-digit, EAN-13 13-digit, GTIN-14 14-digit)
    if clean_code.isdigit() and len(clean_code) < 14:
        for target_len in (12, 13, 14):
            if len(clean_code) < target_len:
                padded = clean_code.zfill(target_len)
                if padded not in candidates:
                    candidates.append(padded)
            
    # 3. Base code for dash or underscore-separated variant codes
    for sep in ('-', '_'):
        if sep in clean_code:
            base = clean_code.split(sep)[0].strip()
            if base and base not in candidates:
                candidates.append(base)
            
    return candidates

def decode_scale_barcode(raw_code):
    """
    Parses retail weighing scale EAN-13 stickers (prefixes 20 or 21):
    Format: PP IIIII WWWWW C
    - PP: '20' or '21' (In-store loose-weight scale prefix)
    - IIIII: 5-digit PLU / Product ID or SKU numeric suffix
    - WWWWW: 5-digit weight in grams (e.g. 01250 = 1.250 kg)
    - C: EAN-13 check digit
    Returns dict {'plu': str, 'grams': int, 'kg': float} or None.
    """
    clean_code = normalize_barcode(raw_code)
    if not (clean_code.isdigit() and len(clean_code) == 13 and clean_code[:2] in ('20', '21')):
        return None
    plu_raw = clean_code[2:7]
    grams_raw = clean_code[7:12]
    try:
        grams = int(grams_raw)
    except ValueError:
        return None
    if grams <= 0:
        return None
    return {
        'plu': plu_raw.lstrip('0') or '0',
        'plu_padded': plu_raw,
        'grams': grams,
        'kg': round(grams / 1000.0, 3),
    }


def find_product_by_barcode(raw_code):
    """
    Resilient, fast product lookup across barcode, SKU (case-insensitive),
    child variants, inventory batches, and retail weighing scale PLU stickers.
    Iterates in order of precision so exact variant barcodes take priority over base codes.
    """
    clean_code = normalize_barcode(raw_code)
    if not clean_code:
        return None
        
    candidates = get_barcode_candidates(clean_code)
    if not candidates:
        return None

    # Batch-fetch matching products in a single query instead of up to 20 sequential lookups
    cand_q = Q()
    for cand in candidates:
        cand_q |= Q(barcode__iexact=cand) | Q(sku__iexact=cand) | Q(gs1_record__gtin__iexact=cand)

    matched_products = list(
        Product.objects.filter(cand_q)
        .select_related('gs1_record', 'parent_product', 'category', 'brand')
        .distinct()
    )
    if matched_products:
        for cand in candidates:
            c_low = cand.lower()
            for p in matched_products:
                if (p.barcode or '').lower() == c_low:
                    return p
            for p in matched_products:
                if (p.sku or '').lower() == c_low:
                    return p
            for p in matched_products:
                if p.gs1_record and (p.gs1_record.gtin or '').lower() == c_low:
                    return p

    # Inventory batch number fallback in a single batched query
    from inventory.models import InventoryBatch
    batch_q = Q()
    for cand in candidates:
        batch_q |= Q(batch_number__iexact=cand)
    batches = list(InventoryBatch.objects.filter(batch_q).select_related('product'))
    if batches:
        for cand in candidates:
            c_low = cand.lower()
            for b in batches:
                if b.product and (b.batch_number or '').lower() == c_low:
                    return b.product

    # 5. Embedded-weight retail weighing scale sticker fallback (20/21 + PLU + grams)
    scale_info = decode_scale_barcode(clean_code)
    if scale_info:
        plu = scale_info['plu']
        if plu.isdigit():
            product = Product.objects.filter(id=int(plu)).first()
            if product:
                return product
        product = Product.objects.filter(
            Q(sku__iexact=plu) | Q(sku__iexact=scale_info['plu_padded']) | Q(sku__iendswith=scale_info['plu_padded'])
        ).first()
        if product:
            return product
            
    return None

def build_pos_product_payload(product, store_obj, raw_barcode=''):
    """
    Builds the optimized POS product payload including real-time store pricing,
    available inventory stock, and loose-pack variant options.
    """
    if not product:
        return None
        
    from catalog.pricing_services import resolve_store_product_and_price
    wp, eff_price, sp_active = resolve_store_product_and_price(
        product, store=store_obj, fallback_any_store=True, create_child_if_live=False
    )
    selling_price = float(eff_price or product.mrp or 0.0)
    is_active_in_store = bool(
        product.sku_status in ('LIVE', 'VERIFIED', 'POS_ONLY') and product.is_active and sp_active
    )
    stock = get_available_stock(product, store=store_obj)

    # Check if this product has loose pack variants
    has_variants = False
    variant_list = []
    variants_qs = []
    if hasattr(product, 'variants'):
        variants_qs = list(product.variants.filter(sku_status='LIVE', is_active=True).order_by('id'))
        if variants_qs:
            has_variants = True
            all_involved = [product] + variants_qs

            # Batch-fetch StoreProducts
            sp_map = {}
            if store_obj:
                for sp in StoreProduct.objects.filter(product__in=all_involved, store=store_obj):
                    sp_map[sp.product_id] = sp
            else:
                for sp in StoreProduct.objects.filter(product__in=all_involved):
                    if sp.product_id not in sp_map:
                        sp_map[sp.product_id] = sp

            # Batch-fetch Inventory Stock
            from inventory.models import Inventory
            from inventory.services import get_product_weight_ratio
            from django.utils import timezone
            from django.db.models import Sum, F

            today = timezone.now().date()
            inv_qs = Inventory.objects.filter(product__in=all_involved).filter(
                Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today)
            ).exclude(bin__shelf__rack__zone__code__iexact='DMG')
            if store_obj:
                inv_qs = inv_qs.filter(store=store_obj)

            inv_map = defaultdict(Decimal)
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

            stock = _resolve_stock(product)

            for v in variants_qs:
                v_wp = sp_map.get(v.id)
                if not v_wp and getattr(v, 'parent_product_id', None):
                    v_wp = sp_map.get(v.parent_product_id)
                if not v_wp:
                    v_wp = wp

                if getattr(v, 'parent_product_id', None) and v_wp and v_wp.product_id != v.id:
                    c_price = calculate_child_store_price(v_wp.price, v, getattr(v, 'parent_product', None) or product)
                    v_selling_price = float(c_price or v.mrp or 0.0)
                else:
                    v_selling_price = float(v_wp.price) if (v_wp and v_wp.price is not None and v_wp.price > 0) else float(v.mrp or 0.0)
                v_img = getattr(v, 'effective_image', None) or getattr(v, 'image_primary', None)
                v_img_url = ''
                if v_img:
                    try:
                        v_img_url = v_img.url
                    except Exception:
                        v_img_url = ''
                
                clean_qty = int(v.net_quantity) if (v.net_quantity and v.net_quantity == int(v.net_quantity)) else v.net_quantity
                weight_str = f"{clean_qty} {v.unit}" if v.net_quantity else (v.name or '')
                label_str = v.variant_label or weight_str
                v_stock = _resolve_stock(v)
                variant_list.append({
                    'id': v.id,
                    'name': v.name,
                    'weight': weight_str,
                    'variant_label': label_str,
                    'unit': v.unit or 'g',
                    'sku': v.sku or v.barcode or '',
                    'barcode': v.barcode or v.sku or '',
                    'mrp': float(v.mrp or v_selling_price),
                    'price': v_selling_price,
                    'store_price': v_selling_price,
                    'available_stock': v_stock,
                    'in_stock': v_stock > 0,
                    'image_url': v_img_url,
                    'is_exchangeable': v.is_exchangeable
                })

    if has_variants and stock <= 0 and variant_list:
        stock = sum(v.get('available_stock', 0) for v in variant_list)

    product_mrp = float(product.mrp) if product.mrp else selling_price
    
    prod_img = getattr(product, 'effective_image', None) or getattr(product, 'image_primary', None)
    prod_img_url = ''
    if prod_img:
        try:
            prod_img_url = prod_img.url
        except Exception:
            prod_img_url = ''
    
    selling_prices_map = {product.id: selling_price}
    for v_dict in variant_list:
        selling_prices_map[v_dict['id']] = v_dict['price']
    cost_map, batches_map = get_pos_cost_map([product] + variants_qs, selling_prices_map, store=store_obj, return_batches=True)
    for v_dict in variant_list:
        v_dict['cost_price'] = cost_map.get(v_dict['id'], round(float(v_dict.get('price') or 0) * 0.85, 2))
        v_dict['cost_batches'] = batches_map.get(v_dict['id'], [])

    return {
        'id': product.id,
        'name': product.name,
        'barcode': product.barcode or raw_barcode,
        'sku': product.sku or product.barcode or raw_barcode,
        'unit': product.unit or 'g',
        'is_loose_item': bool(getattr(product, 'is_loose_item', False) or has_variants),
        'mrp': product_mrp,
        'price': selling_price,
        'store_price': selling_price,
        'cost_price': cost_map.get(product.id, round(selling_price * 0.85, 2)),
        'cost_batches': batches_map.get(product.id, []),
        'available_stock': stock,
        'in_stock': stock > 0 or (has_variants and any(v.get('available_stock', 0) > 0 for v in variant_list)),
        'image_url': prod_img_url,
        'is_active_in_store': is_active_in_store,
        'sku_status': product.sku_status,
        'search_keywords': product.search_keywords or '',
        'is_exchangeable': product.is_exchangeable,
        'has_variants': has_variants,
        'variants': variant_list
    }
