"""
Enterprise Bulk Inventory Preloader
==================================
Optimizes Django REST Framework serialization for inventory & catalog endpoints.
Eliminates N+1 database queries by batch-fetching and mapping physical stock,
shelf bins, expiry dates, cost prices, and batches in O(1) in-memory lookups.
"""

from decimal import Decimal
from django.utils import timezone
from inventory.models import Inventory, InventoryBatch
from inventory.services import get_product_weight_ratio


def build_preloaded_inventory_map(store_products, store):
    """
    Industry-standard O(1) in-memory inventory lookup preloader.
    Replaces thousands of sequential N+1 queries with exactly 2 bulk SQL queries:
    1. Bulk Inventory records with select_related('bin', 'batch')
    2. Bulk InventoryBatch records

    Returns:
        dict: { store_product.id: {
            'on_hand': Decimal,
            'reserved': Decimal,
            'quarantined': Decimal,
            'available': int or Decimal,
            'cost_price': float,
            'expiry_date': str or None,
            'bins': list,
            'batches': list
        }}
    """
    if not store_products:
        return {}

    target_ids = set()
    ratios = {}
    for sp in store_products:
        p = sp.product
        if p.parent_product_id:
            ratio, parent = get_product_weight_ratio(p)
            parent_id = parent.id if parent else p.parent_product_id
            target_ids.add(p.id)
            target_ids.add(parent_id)
            ratios[p.id] = (ratio, parent_id)
        else:
            target_ids.add(p.id)
            ratios[p.id] = (Decimal('1.000'), None)

    # 1. Bulk fetch all inventory rows for the entire page in ONE query
    inv_qs = Inventory.objects.filter(product_id__in=target_ids).select_related(
        'batch', 'vendor', 'batch__vendor', 'bin__shelf__rack__zone__store'
    )
    if store:
        inv_qs = inv_qs.filter(store=store)
    all_invs = list(inv_qs)

    # 2. Bulk fetch all batches in ONE query
    all_batches = list(InventoryBatch.objects.filter(product_id__in=target_ids).order_by('-id'))

    inv_by_prod = {}
    for inv in all_invs:
        inv_by_prod.setdefault(inv.product_id, []).append(inv)

    batch_by_prod = {}
    for b in all_batches:
        batch_by_prod.setdefault(b.product_id, []).append(b)

    today = timezone.now().date()
    preloaded = {}

    for sp in store_products:
        p = sp.product
        ratio, parent_id = ratios[p.id]
        target_id = parent_id if parent_id else p.id

        t_invs = inv_by_prod.get(target_id, [])
        t_batches = batch_by_prod.get(target_id, [])

        on_hand = sum((i.on_hand or Decimal('0')) for i in t_invs)
        reserved = sum((i.reserved or Decimal('0')) for i in t_invs)
        quarantined = sum((i.quarantined or Decimal('0')) for i in t_invs)

        # Cost price calculation
        invs_with_batch = [i for i in t_invs if i.batch and i.batch.purchase_price]
        invs_with_batch.sort(key=lambda x: x.batch.created_at, reverse=True)
        cost_price = 0.0
        if invs_with_batch:
            raw_cost = Decimal(str(invs_with_batch[0].batch.purchase_price))
            cost_price = float((raw_cost * ratio).quantize(Decimal('0.01')))
        elif t_batches and t_batches[0].purchase_price:
            raw_cost = Decimal(str(t_batches[0].purchase_price))
            cost_price = float((raw_cost * ratio).quantize(Decimal('0.01')))

        # Expiry date
        active_invs_with_exp = [i for i in t_invs if i.batch and i.batch.expiry_date and i.on_hand > (i.quarantined or 0)]
        active_invs_with_exp.sort(key=lambda x: x.batch.expiry_date)
        exp_date = str(active_invs_with_exp[0].batch.expiry_date) if active_invs_with_exp else (str(sp.expiry_date) if sp.expiry_date else None)

        # Available calculation
        unexpired_invs = [i for i in t_invs if not i.batch or not i.batch.expiry_date or i.batch.expiry_date >= today]
        base_available = sum(i.available for i in unexpired_invs)

        if p.parent_product_id or (parent_id and parent_id != p.id):
            avail = int(base_available / ratio) if (base_available > 0 and ratio > 0) else 0
        else:
            avail = max(Decimal('0'), on_hand - reserved - quarantined)

        # Bins
        bins = [{
            'id': i.id,
            'inventory_id': i.id,
            'bin_id': i.bin.id if i.bin else None,
            'bin_barcode': i.bin.barcode if i.bin else 'UNASSIGNED',
            'on_hand': i.on_hand,
            'reserved': i.reserved,
            'quarantined': i.quarantined,
            'available': i.available,
            'batch_id': i.batch.id if i.batch else None,
            'batch_number': i.batch.batch_number if i.batch else None,
            'batch_manufacture_date': str(i.batch.manufacture_date) if (i.batch and i.batch.manufacture_date) else None,
            'batch_expiry_date': str(i.batch.expiry_date) if (i.batch and i.batch.expiry_date) else None,
            'batch_purchase_price': str(i.batch.purchase_price) if (i.batch and i.batch.purchase_price) else None,
            'batch_mrp': str(i.batch.mrp) if (i.batch and i.batch.mrp) else (str(p.mrp) if p.mrp else None),
            'batch_selling_price': str(i.batch.selling_price) if (i.batch and i.batch.selling_price) else None,
        } for i in t_invs if i.bin and (i.on_hand or 0) > 0]

        # Batches
        batches_data = []
        for b in t_batches:
            stock = sum(i.on_hand for i in t_invs if i.batch_id == b.id)
            batches_data.append({
                'id': b.id,
                'batch_number': b.batch_number,
                'manufacture_date': str(b.manufacture_date) if b.manufacture_date else None,
                'expiry_date': str(b.expiry_date) if b.expiry_date else None,
                'purchase_price': str(b.purchase_price),
                'mrp': str(b.mrp or p.mrp or 0.00),
                'selling_price': str(b.selling_price) if b.selling_price else None,
                'created_at': b.created_at.strftime('%Y-%m-%d %H:%M') if b.created_at else None,
                'stock': float(stock)
            })

        # Vendor resolution (O(1) from preloaded inventory)
        vendor_id = None
        vendor_name = "Store Owned (Self)"
        for i in t_invs:
            if (i.on_hand or 0) > 0:
                v_obj = i.vendor or (i.batch.vendor if i.batch else None)
                if v_obj:
                    vendor_id = v_obj.id
                    vendor_name = v_obj.name or vendor_name
                    break

        preloaded[sp.id] = {
            'on_hand': on_hand,
            'reserved': reserved,
            'quarantined': quarantined,
            'available': avail,
            'cost_price': cost_price,
            'expiry_date': exp_date,
            'bins': bins,
            'batches': batches_data,
            'vendor_id': vendor_id,
            'vendor_name': vendor_name,
        }

    return preloaded
