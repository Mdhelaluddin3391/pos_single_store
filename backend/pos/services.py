import uuid
from decimal import Decimal
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from catalog.barcode_services import get_barcode_candidates, normalize_barcode
from core.utils.dates import parse_indian_date
from .models import PosItem, PosItemBatch


def find_pos_item_by_barcode(store, raw_barcode):
    """Resolve a lean PosItem in a store by primary GTIN, SKU ID, or secondary ProductBarcode GTIN."""
    if not store or not raw_barcode:
        return None
    raw_str = str(raw_barcode).strip()
    clean = normalize_barcode(raw_str)
    candidates = get_barcode_candidates(clean) if clean else [raw_str]
    qs = PosItem.objects.filter(store=store, is_active=True).select_related('category', 'brand', 'vendor', 'linked_online_product')
    # 1. Primary GTIN
    hit = qs.filter(barcode__in=candidates).first()
    if hit:
        return hit
    # 2. Editable SKU ID
    hit = qs.filter(sku__iexact=raw_str).first()
    if hit:
        return hit
    # 3. Secondary / Multiple GTINs (ProductBarcode)
    try:
        from accounting.models import ProductBarcode
        pb = ProductBarcode.objects.select_related('pos_item').filter(
            pos_item__store=store,
            pos_item__is_active=True,
            barcode__in=candidates,
            is_active=True,
        ).first()
        if pb and pb.pos_item:
            return pb.pos_item
    except Exception:
        pass
    return None


def _build_batch_dicts(batches_iterable, eff_mrp: float, eff_sp: float) -> list[dict]:
    return [
        {
            'batch_id': b.id,
            'batch_number': b.batch_number,
            'vendor_id': b.vendor_id,
            'vendor_name': b.vendor.name if b.vendor_id and getattr(b, 'vendor', None) else '',
            'invoice_number': b.invoice_number or '',
            'cost_pending': b.cost_pending,
            'purchase_price': float(b.purchase_cost),
            'mrp': float(b.mrp or eff_mrp),
            'selling_price': float(b.selling_price) if b.selling_price else eff_sp,
            'expiry_date': str(b.expiry_date) if b.expiry_date else None,
            'available': float(b.quantity),
        }
        for b in batches_iterable
    ]


def serialize_pos_item_for_billing(item, batches_override=None, extra_gtins_override=None):
    """Return a lightweight POS catalog/scanner dict compatible with PosPage & Store App.

    Pass `batches_override` and `extra_gtins_override` (via `serialize_pos_items_bulk`)
    to eliminate N+1 queries when serializing catalogs.
    """
    eff_mrp = float(item.mrp if item.mrp and item.mrp > 0 else item.selling_price)
    eff_sp = float(item.selling_price)
    eff_cost = float(item.purchase_cost or Decimal('0.00'))
    if batches_override is not None:
        batches = _build_batch_dicts(batches_override, eff_mrp, eff_sp)
    else:
        qs_b = item.batches.filter(quantity__gt=0).select_related('vendor').order_by('expiry_date', 'created_at')
        batches = _build_batch_dicts(qs_b, eff_mrp, eff_sp)
    if extra_gtins_override is not None:
        extra_gtins = list(extra_gtins_override)
    else:
        try:
            from accounting.models import ProductBarcode
            extra_gtins = list(
                ProductBarcode.objects.filter(pos_item=item, is_active=True)
                .values_list('barcode', flat=True)
            )
        except Exception:
            extra_gtins = []
    return {
        'id': f"pos_{item.id}",
        'pos_item_id': item.id,
        'product_id': item.linked_online_product_id,
        'item_source': 'POS_ITEM',
        'is_pos_item': True,
        'name': item.name,
        'barcode': item.barcode,
        'gtin': item.barcode,
        'extra_gtins': extra_gtins,
        'sku': (item.sku or item.barcode),
        'price': eff_sp,
        'store_price': eff_sp,
        'mrp': eff_mrp,
        'cost_price': eff_cost,
        'cost_batches': batches,
        'expiry_date': str(item.expiry_date) if item.expiry_date else None,
        'available_stock': float(item.stock_quantity),
        'in_stock': item.stock_quantity > 0,
        'unit': item.unit or 'pcs',
        'is_loose_item': item.is_loose_item,
        'is_returnable': bool(getattr(item, 'is_returnable', True)),
        'return_window_days': int(getattr(item, 'return_window_days', 7) or 7),
        'hsn_code': item.hsn_code or '',
        'gst_rate': float(item.gst_rate or Decimal('0.00')),
        'category_id': item.category_id,
        'category_name': item.category.name if item.category_id else '',
        'brand_id': item.brand_id,
        'brand_name': item.brand.name if item.brand_id else '',
        'vendor_id': item.vendor_id,
        'vendor_name': item.vendor.name if item.vendor_id else '',
        'vendor_type': item.vendor.vendor_type if item.vendor_id else '',
        'search_keywords': item.search_keywords or '',
        'sku_status': 'POS_ONLY',
        'has_variants': False,
        'variants': [],
    }


def serialize_pos_items_bulk(items) -> list[dict]:
    """O(1)-query bulk serializer for PosItem catalogs (zero N+1 regardless of catalog size)."""
    item_list = list(items)
    if not item_list:
        return []
    item_ids = [it.id for it in item_list]

    batches_by_item: dict[int, list] = {iid: [] for iid in item_ids}
    for b in (
        PosItemBatch.objects.filter(pos_item_id__in=item_ids, quantity__gt=0)
        .select_related('vendor')
        .order_by('expiry_date', 'created_at')
    ):
        batches_by_item.setdefault(b.pos_item_id, []).append(b)

    gtins_by_item: dict[int, list[str]] = {iid: [] for iid in item_ids}
    try:
        from accounting.models import ProductBarcode
        for pid, code in (
            ProductBarcode.objects.filter(pos_item_id__in=item_ids, is_active=True)
            .values_list('pos_item_id', 'barcode')
        ):
            if pid is not None and code:
                gtins_by_item.setdefault(pid, []).append(code)
    except Exception:
        pass

    return [
        serialize_pos_item_for_billing(
            it,
            batches_override=batches_by_item.get(it.id, []),
            extra_gtins_override=gtins_by_item.get(it.id, []),
        )
        for it in item_list
    ]


def _resolve_pos_vendor(data):
    raw_vid = data.get('vendor_id') if data.get('vendor_id') not in (None, '') else data.get('vendor')
    if raw_vid and str(raw_vid).isdigit():
        from vendors.models import Vendor
        return Vendor.objects.filter(id=int(raw_vid)).first()
    return None


_POS_KEYWORD_SYNONYMS = {
    'rice': ['chawal', 'basmati'],
    'chawal': ['rice'],
    'atta': ['flour', 'gehu', 'wheat'],
    'flour': ['atta', 'gehu'],
    'dal': ['pulses', 'arhar', 'toor', 'moong', 'masoor'],
    'sugar': ['cheeni', 'chini', 'sakkar'],
    'cheeni': ['sugar', 'chini'],
    'oil': ['tel', 'cooking oil'],
    'jaggery': ['gud', 'gur', 'mitha'],
    'gud': ['jaggery', 'gur'],
    'milk': ['doodh'],
    'salt': ['namak'],
    'tea': ['chai', 'patti'],
    'potato': ['aloo'],
    'onion': ['pyaz', 'kanda'],
    'tomato': ['tamatar'],
}


def _auto_generate_pos_keywords(name, unit='', is_loose=False, category_obj=None, brand_obj=None):
    import re
    raw_parts = [name]
    if brand_obj and getattr(brand_obj, 'name', ''):
        raw_parts.append(brand_obj.name)
    if category_obj and getattr(category_obj, 'name', ''):
        raw_parts.append(category_obj.name)
    if is_loose:
        raw_parts.append('loose')
    if unit:
        raw_parts.append(unit)

    tokens = []
    seen = set()
    for word in re.split(r'[\s,()/.-]+', ' '.join(raw_parts).lower()):
        w = word.strip()
        if len(w) < 2 and w not in ('g', 'l'):
            continue
        if w not in seen:
            seen.add(w)
            tokens.append(w)
        for syn in _POS_KEYWORD_SYNONYMS.get(w, ()):
            if syn not in seen:
                seen.add(syn)
                tokens.append(syn)
    return ', '.join(tokens[:14])


@transaction.atomic
def create_or_update_pos_item(store, user, data):
    """
    Create or restock/update a lean PosItem with minimal counter fields:
    name, barcode (auto-generated if blank), selling_price, mrp, purchase_cost,
    expiry_date, quantity, unit, gst_rate, hsn_code, category_id, brand_id, search_keywords.
    """
    from catalog.models import Brand, Category

    raw_barcode = str(data.get('barcode') or '').strip()
    clean_barcode = normalize_barcode(raw_barcode) if raw_barcode else ''
    allow_existing = str(data.get('allow_existing', '')).lower() in ('true', '1', 'yes') or bool(data.get('allow_existing') is True)

    existing = find_pos_item_by_barcode(store, clean_barcode) if clean_barcode else None
    if existing and not allow_existing:
        raise ValueError(f'POS item with barcode "{existing.barcode}" already exists ({existing.name}).')

    name = str(data.get('name') or '').strip()
    if not existing and not name:
        raise ValueError('Product name is required.')

    mrp_raw = data.get('mrp')
    sp_raw = data.get('selling_price')
    mrp = Decimal(str(mrp_raw)).quantize(Decimal('0.01')) if mrp_raw not in (None, '') else Decimal('0.00')
    selling_price = Decimal(str(sp_raw)).quantize(Decimal('0.01')) if sp_raw not in (None, '') else Decimal('0.00')
    if selling_price <= Decimal('0.00') and mrp > Decimal('0.00'):
        selling_price = mrp
    if selling_price <= Decimal('0.00'):
        raise ValueError('MRP or Selling price must be greater than ₹0.')

    purchase_price = Decimal(str(data.get('purchase_price') or data.get('purchase_cost') or '0')).quantize(Decimal('0.01'))
    if mrp <= Decimal('0.00'):
        mrp = selling_price
    elif selling_price > mrp:
        raise ValueError(f'Selling price (₹{selling_price}) cannot exceed printed MRP (₹{mrp}).')

    raw_sku = str(data.get('sku') or '').strip()[:100]
    is_returnable_raw = data.get('is_returnable')
    has_returnable = is_returnable_raw is not None
    is_returnable_val = str(is_returnable_raw).lower() in ('true', '1', 'yes') if isinstance(is_returnable_raw, str) else bool(is_returnable_raw)
    rw_raw = data.get('return_window_days')
    rw_val = None
    if rw_raw not in (None, ''):
        try:
            rw_val = max(0, min(365, int(rw_raw)))
        except (TypeError, ValueError):
            rw_val = None

    qty_raw = data.get('quantity')
    quantity = Decimal(str(qty_raw)).quantize(Decimal('0.001')) if qty_raw not in (None, '') else Decimal('0.000')
    if quantity < Decimal('0.000') or purchase_price < Decimal('0.00'):
        raise ValueError('Quantity and purchase cost cannot be negative.')

    gst_rate = Decimal(str(data.get('gst_rate') or '0')).quantize(Decimal('0.01'))
    hsn_code = str(data.get('hsn_code') or '').strip()[:20]
    unit = str(data.get('unit') or 'pcs').strip()[:20] or 'pcs'
    search_keywords = str(data.get('search_keywords') or '').strip()
    is_loose = bool(data.get('is_loose_item', False))
    auto_format_name = str(data.get('auto_format_name', '')).lower() in ('true', '1', 'yes')
    if is_loose and auto_format_name and name and '(loose' not in name.lower():
        name = f"{name} (Loose / {unit})"[:200]

    raw_expiry = str(data.get('expiry_date') or '').strip()
    expiry_date_obj = None
    if raw_expiry:
        expiry_date_obj = parse_indian_date(raw_expiry)
        if not expiry_date_obj:
            raise ValueError('Invalid expiry date format. Use YYYY-MM-DD or DD-MM-YYYY.')

    category_obj = None
    cat_id = data.get('category_id')
    if cat_id and str(cat_id).isdigit():
        category_obj = Category.objects.filter(id=int(cat_id)).first()

    brand_obj = None
    brand_id = data.get('brand_id')
    if brand_id and str(brand_id).isdigit():
        brand_obj = Brand.objects.filter(id=int(brand_id)).first()

    if not existing and not search_keywords:
        search_keywords = _auto_generate_pos_keywords(
            name,
            unit=unit,
            is_loose=is_loose,
            category_obj=category_obj,
            brand_obj=brand_obj,
        )

    vendor_obj = _resolve_pos_vendor(data)
    invoice_number = str(data.get('distributor_invoice_number') or data.get('invoice_number') or '').strip()[:80]
    cost_pending = str(data.get('cost_pending', '')).lower() in ('true', '1', 'yes') or bool(data.get('cost_pending') is True)
    if vendor_obj and getattr(vendor_obj, 'vendor_type', '') == 'CONSIGNMENT_PARTNER':
        purchase_price = Decimal('0.00')
        cost_pending = False

    if existing:
        item = PosItem.objects.select_for_update().get(pk=existing.pk)
        if name:
            item.name = name[:200]
        if raw_sku:
            item.sku = raw_sku
        if sp_raw not in (None, '') and selling_price > Decimal('0.00'):
            item.selling_price = selling_price
        if mrp > Decimal('0.00'):
            item.mrp = mrp
        if purchase_price > Decimal('0.00'):
            item.purchase_cost = purchase_price
        if expiry_date_obj and (not item.expiry_date or expiry_date_obj < item.expiry_date):
            item.expiry_date = expiry_date_obj
        if gst_rate != item.gst_rate:
            item.gst_rate = gst_rate
        if hsn_code:
            item.hsn_code = hsn_code
        if has_returnable:
            item.is_returnable = is_returnable_val
        if rw_val is not None:
            item.return_window_days = rw_val
        if 'unit' in data and unit:
            item.unit = unit
        if 'is_loose_item' in data:
            item.is_loose_item = is_loose
        if category_obj:
            item.category = category_obj
        if brand_obj:
            item.brand = brand_obj
        if vendor_obj:
            item.vendor = vendor_obj
        if search_keywords:
            existing_kws = [k.strip() for k in (item.search_keywords or '').split(',') if k.strip()]
            new_kws = [k.strip() for k in search_keywords.split(',') if k.strip()]
            merged = []
            seen = set()
            for k in existing_kws + new_kws:
                kl = k.lower()
                if kl not in seen:
                    seen.add(kl)
                    merged.append(k)
            item.search_keywords = ', '.join(merged)
        created_flag = False
    else:
        bc_val = clean_barcode or PosItem.generate_pos_barcode(store_id=store.id, is_loose=is_loose)
        item = PosItem(
            store=store,
            name=name[:200],
            barcode=bc_val,
            sku=raw_sku or bc_val,
            selling_price=selling_price,
            mrp=mrp,
            purchase_cost=purchase_price,
            expiry_date=expiry_date_obj,
            stock_quantity=Decimal('0.000'),
            unit=unit,
            is_loose_item=is_loose,
            gst_rate=gst_rate,
            hsn_code=hsn_code,
            is_returnable=is_returnable_val if has_returnable else True,
            return_window_days=rw_val if rw_val is not None else 7,
            category=category_obj,
            brand=brand_obj,
            vendor=vendor_obj,
            search_keywords=search_keywords,
            is_active=True,
            created_by=user if getattr(user, 'is_authenticated', False) else None,
        )
        created_flag = True

    if quantity > Decimal('0.000'):
        item.stock_quantity = (item.stock_quantity or Decimal('0.000')) + quantity
    item.save()

    if quantity > Decimal('0.000'):
        batch_no = f"POS-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:5].upper()}"
        PosItemBatch.objects.create(
            pos_item=item,
            vendor=vendor_obj or item.vendor,
            invoice_number=invoice_number,
            cost_pending=cost_pending,
            batch_number=batch_no,
            purchase_cost=purchase_price,
            mrp=mrp,
            expiry_date=expiry_date_obj,
            quantity=quantity,
        )

    return item, created_flag


@transaction.atomic
def deduct_pos_item_stock(pos_item, qty, batch_id=None):
    """FEFO-deduct stock from a lean PosItem (skipping expired batches, honoring explicit batch_id) and return (avg_unit_cost, primary_vendor)."""
    from django.db.models import Q
    locked = PosItem.objects.select_for_update().get(pk=pos_item.pk)
    req = Decimal(str(qty))
    if locked.stock_quantity < req:
        raise ValueError(f'Out of stock: {locked.name}. Only {locked.stock_quantity} available.')

    today = timezone.localdate()
    rem = req
    base_qs = PosItemBatch.objects.select_for_update(of=('self',)).select_related('vendor').filter(
        pos_item=locked, quantity__gt=0
    ).filter(
        Q(expiry_date__isnull=True) | Q(expiry_date__gte=today)
    )

    ordered_batches = []
    if batch_id:
        explicit = base_qs.filter(id=batch_id).first()
        if explicit:
            ordered_batches.append(explicit)
            ordered_batches.extend(list(base_qs.exclude(id=explicit.id).order_by(F('expiry_date').asc(nulls_last=True), 'created_at')))
        else:
            ordered_batches = list(base_qs.order_by(F('expiry_date').asc(nulls_last=True), 'created_at'))
    else:
        ordered_batches = list(base_qs.order_by(F('expiry_date').asc(nulls_last=True), 'created_at'))

    total_cost = Decimal('0.00')
    primary_vendor = None
    for b in ordered_batches:
        if rem <= Decimal('0.000'):
            break
        take = min(b.quantity, rem)
        b.quantity -= take
        b.save(update_fields=['quantity'])
        if primary_vendor is None and b.vendor_id:
            primary_vendor = b.vendor
        total_cost += take * Decimal(str(b.purchase_cost or locked.purchase_cost or '0.00'))
        rem -= take

    if rem > Decimal('0.000'):
        total_cost += rem * Decimal(str(locked.purchase_cost or '0.00'))

    if primary_vendor is None:
        primary_vendor = locked.vendor

    locked.stock_quantity -= req
    locked.save(update_fields=['stock_quantity'])

    avg_unit_cost = (total_cost / req).quantize(Decimal('0.01')) if req > 0 else Decimal('0.00')
    return avg_unit_cost, primary_vendor


@transaction.atomic
def promote_pos_item_to_online(pos_item, user, category=None):
    """Promote a lean PosItem into a full Online SKU (catalog.Product) without losing or double-counting stock."""
    from catalog.models import Category, Product, StoreProduct
    from inventory.models import Inventory, InventoryBatch, StockMovement
    from warehouse.models import Bin, Rack, Shelf, Zone

    pos_item = PosItem.objects.select_for_update().get(pk=pos_item.pk)
    if pos_item.is_loose_item:
        raise ValueError(
            'Loose / weight-based POS items cannot be promoted to Online Catalog. Only packaged barcode SKUs sell online.'
        )

    if pos_item.linked_online_product_id:
        return pos_item.linked_online_product, False

    tenant_obj = getattr(pos_item.store, 'tenant', None)
    existing_qs = Product.objects.filter(barcode=pos_item.barcode)
    if tenant_obj is not None:
        existing_qs = existing_qs.filter(tenant=tenant_obj)
    existing_online = existing_qs.first()
    if existing_online:
        pos_item.linked_online_product = existing_online
        pos_item.save(update_fields=['linked_online_product'])
        return existing_online, False

    target_cat = category or pos_item.category
    if not target_cat:
        target_cat, _ = Category.objects.get_or_create(
            tenant=tenant_obj,
            name='General & Counter',
            defaults={'level': 'L1', 'display_order': 999},
        )

    product = Product.objects.create(
        tenant=tenant_obj,
        category=target_cat,
        brand=pos_item.brand,
        name=pos_item.name,
        mrp=pos_item.mrp or pos_item.selling_price,
        net_quantity=Decimal('1.00'),
        unit=pos_item.unit or 'pcs',
        gst_rate=pos_item.gst_rate or Decimal('0.00'),
        hsn_code=pos_item.hsn_code or '',
        search_keywords=pos_item.search_keywords or '',
        barcode=pos_item.barcode,
        sku=pos_item.barcode,
        sku_status='DRAFT',
        is_active=False,
        is_loose_item=pos_item.is_loose_item,
        submitted_by=user if getattr(user, 'is_authenticated', False) else None,
        submitted_at=timezone.now(),
    )

    StoreProduct.objects.get_or_create(
        store=pos_item.store,
        product=product,
        defaults={
            'price': pos_item.selling_price,
            'purchase_price': pos_item.purchase_cost,
            'is_active': False,
            'expiry_date': pos_item.expiry_date,
        },
    )

    if pos_item.stock_quantity > 0:
        bin_obj = (
            Bin.objects.filter(shelf__rack__zone__store=pos_item.store)
            .exclude(shelf__rack__zone__code__iexact='DMG')
            .order_by('id')
            .first()
        )
        if not bin_obj:
            zone, _ = Zone.objects.get_or_create(store=pos_item.store, code='A', defaults={'name': 'Main Zone'})
            rack, _ = Rack.objects.get_or_create(zone=zone, rack_number=1)
            shelf, _ = Shelf.objects.get_or_create(rack=rack, level=1, defaults={'shelf_code': 'S1'})
            bin_obj, _ = Bin.objects.get_or_create(shelf=shelf, bin_number=1)

        batch = InventoryBatch.objects.create(
            product=product,
            vendor=pos_item.vendor,
            batch_number=f"PROMO-{pos_item.id}-{uuid.uuid4().hex[:5].upper()}",
            purchase_price=pos_item.purchase_cost or Decimal('0.00'),
            mrp=pos_item.mrp or pos_item.selling_price,
            expiry_date=pos_item.expiry_date,
        )
        inv = Inventory.objects.create(
            store=pos_item.store,
            product=product,
            vendor=pos_item.vendor,
            batch=batch,
            bin=bin_obj,
            on_hand=pos_item.stock_quantity,
        )
        StockMovement.objects.create(
            inventory=inv,
            movement_type='INBOUND',
            quantity=pos_item.stock_quantity,
            reference_id=f'PROMOTED_FROM_POS_ITEM_{pos_item.id}',
            performed_by=user if getattr(user, 'is_authenticated', False) else None,
        )

    pos_item.linked_online_product = product
    # Zero out PosItem counter stock once transferred into Inventory to eliminate 2x stock valuation double-counting
    pos_item.stock_quantity = Decimal('0.000')
    pos_item.batches.filter(quantity__gt=0).update(quantity=Decimal('0.000'))
    pos_item.save(update_fields=['linked_online_product', 'stock_quantity'])
    return product, True


@transaction.atomic
def inbound_pos_item(pos_item, user, data):
    """
    Restock a lean PosItem directly into counter stock & PosItemBatch.
    Supports packaged POS items and loose weight-based POS items, plus vendor & optional/pending cost.
    """
    locked = PosItem.objects.select_for_update().get(pk=pos_item.pk)

    raw_total = data.get('total_quantity') if data.get('total_quantity') not in (None, '') else data.get('quantity')
    try:
        total_qty = Decimal(str(raw_total or '0')).quantize(Decimal('0.001'))
    except Exception:
        raise ValueError('Invalid total quantity.')
    if total_qty <= Decimal('0.000'):
        raise ValueError('Total quantity must be greater than 0.')

    try:
        damaged_qty = Decimal(str(data.get('damaged_quantity') or '0')).quantize(Decimal('0.001'))
    except Exception:
        raise ValueError('Invalid damaged quantity.')
    if damaged_qty < Decimal('0.000') or damaged_qty > total_qty:
        raise ValueError('Damaged quantity must be between 0 and total quantity.')

    sound_qty = (total_qty - damaged_qty).quantize(Decimal('0.001'))
    resolved_vendor = _resolve_pos_vendor(data)
    vendor_obj = resolved_vendor or locked.vendor
    is_consignment = bool(vendor_obj and getattr(vendor_obj, 'vendor_type', '') == 'CONSIGNMENT_PARTNER')
    cost_pending = False if is_consignment else (
        str(data.get('cost_pending', '')).lower() in ('true', '1', 'yes') or bool(data.get('cost_pending') is True)
    )
    invoice_number = str(data.get('distributor_invoice_number') or data.get('invoice_number') or '').strip()[:80]

    try:
        total_price = Decimal(str(data.get('total_price') or '0')).quantize(Decimal('0.01'))
    except Exception:
        total_price = Decimal('0.00')
    if total_price < Decimal('0.00'):
        raise ValueError('Total purchase price cannot be negative.')

    if is_consignment or cost_pending or total_price <= Decimal('0.00'):
        unit_cost = Decimal('0.00')
    else:
        unit_cost = (total_price / total_qty).quantize(Decimal('0.01'))

    mrp_raw = data.get('mrp')
    mrp = Decimal(str(mrp_raw)).quantize(Decimal('0.01')) if mrp_raw not in (None, '') else (locked.mrp or locked.selling_price)
    if mrp < Decimal('0.00'):
        raise ValueError('MRP cannot be negative.')

    sp_raw = data.get('selling_price')
    batch_sp = None
    if sp_raw not in (None, ''):
        try:
            sp_dec = Decimal(str(sp_raw)).quantize(Decimal('0.01'))
            if sp_dec > Decimal('0.00'):
                batch_sp = sp_dec
        except Exception:
            batch_sp = None

    raw_expiry = str(data.get('expiry_date') or '').strip()
    expiry_date_obj = None
    if raw_expiry:
        expiry_date_obj = parse_indian_date(raw_expiry)
        if not expiry_date_obj:
            raise ValueError('Invalid expiry date format. Use YYYY-MM-DD or DD-MM-YYYY.')

    batch_number = str(data.get('batch_number') or '').strip() or (
        f"POS-INB-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:5].upper()}"
    )

    if sound_qty > Decimal('0.000'):
        locked.stock_quantity = (locked.stock_quantity or Decimal('0.000')) + sound_qty
        if resolved_vendor:
            locked.vendor = resolved_vendor
        if unit_cost > Decimal('0.00'):
            locked.purchase_cost = unit_cost
        if mrp > Decimal('0.00'):
            locked.mrp = mrp
        if batch_sp is not None and batch_sp > Decimal('0.00'):
            if locked.mrp and batch_sp > locked.mrp:
                raise ValueError(f'Selling price (₹{batch_sp}) cannot exceed MRP (₹{locked.mrp}).')
            locked.selling_price = batch_sp
        if expiry_date_obj and (not locked.expiry_date or expiry_date_obj < locked.expiry_date):
            locked.expiry_date = expiry_date_obj
        locked.save()

    if sound_qty > Decimal('0.000') or damaged_qty > Decimal('0.000'):
        PosItemBatch.objects.create(
            pos_item=locked,
            vendor=vendor_obj,
            invoice_number=invoice_number,
            cost_pending=cost_pending,
            batch_number=batch_number[:80],
            purchase_cost=unit_cost,
            mrp=mrp if mrp > Decimal('0.00') else locked.selling_price,
            selling_price=batch_sp,
            expiry_date=expiry_date_obj,
            quantity=sound_qty,
        )

    # Record Accounts Payable DistributorInvoice when credit supplier invoice & total_price > 0
    if vendor_obj and not is_consignment and total_price > Decimal('0.00') and invoice_number:
        from vendors.models import DistributorInvoice
        from datetime import timedelta
        if not DistributorInvoice.objects.filter(vendor=vendor_obj, store=locked.store, invoice_number=invoice_number).exists():
            cdays = int(getattr(vendor_obj, 'credit_period_days', 0) or 0)
            today = timezone.localdate()
            DistributorInvoice.objects.create(
                vendor=vendor_obj,
                store=locked.store,
                invoice_number=invoice_number,
                invoice_date=today,
                credit_period_days=cdays,
                due_date=today + timedelta(days=cdays),
                total_amount=total_price,
                paid_amount=Decimal('0.00'),
                status='UNPAID',
                notes=f"Auto-logged from POS Counter Inbound ({locked.name} × {total_qty:g}, damaged {damaged_qty:g})",
            )

    return locked, sound_qty, damaged_qty, batch_number

