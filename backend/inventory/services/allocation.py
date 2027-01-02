import logging
from collections import defaultdict
from decimal import Decimal
from django.db.models import F, Q
from django.utils import timezone
from ..models import Inventory, InventoryBatch, StockMovement

logger = logging.getLogger(__name__)

from .units import get_product_weight_ratio


def resolve_product_batch_cost(product, store=None, batch_id=None, qty=Decimal('1.000')):
    """
    Resolve live unexpired wholesale purchase cost per sale unit for POS margin protection.
    When multiple batches are present, calculates weighted-average FIFO/FEFO cost across
    the active layers that will be depleted for the specified line quantity.
    Returns (cost_price: Decimal, store_inv: Inventory|None, latest_batch: InventoryBatch|None).
    """
    today_date = timezone.now().date()
    store_filter = {'store_id': store.id if hasattr(store, 'id') else store} if store else {}
    inv_expiry_q = Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today_date)
    batch_expiry_q = Q(expiry_date__isnull=True) | Q(expiry_date__gte=today_date)

    ratio, parent = get_product_weight_ratio(product)

    # 1. Explicit batch_id matching if specified by cashier / order line
    if batch_id:
        try:
            bid = int(batch_id)
            spec_inv = (
                Inventory.objects.filter(product=product, batch_id=bid, on_hand__gt=0, **store_filter)
                .select_related('batch', 'vendor', 'batch__vendor')
                .first()
            )
            if spec_inv and spec_inv.batch:
                cp = Decimal(str(spec_inv.batch.purchase_price or '0.00')).quantize(Decimal('0.01'))
                return cp, spec_inv, spec_inv.batch
            spec_batch = InventoryBatch.objects.filter(id=bid, product=product).select_related('vendor').first()
            if spec_batch:
                cp = Decimal(str(spec_batch.purchase_price or '0.00')).quantize(Decimal('0.01'))
                return cp, None, spec_batch
            if parent:
                spec_inv_parent = (
                    Inventory.objects.filter(product=parent, batch_id=bid, on_hand__gt=0, **store_filter)
                    .select_related('batch', 'vendor', 'batch__vendor')
                    .first()
                )
                if spec_inv_parent and spec_inv_parent.batch:
                    cp = (Decimal(str(spec_inv_parent.batch.purchase_price or '0.00')) * ratio).quantize(Decimal('0.01'))
                    return cp, spec_inv_parent, spec_inv_parent.batch
                spec_batch_parent = InventoryBatch.objects.filter(id=bid, product=parent).select_related('vendor').first()
                if spec_batch_parent:
                    cp = (Decimal(str(spec_batch_parent.purchase_price or '0.00')) * ratio).quantize(Decimal('0.01'))
                    return cp, None, spec_batch_parent
        except (ValueError, TypeError):
            pass

    def _get_latest_batch(target, require_positive=True):
        qs = InventoryBatch.objects.filter(product=target).filter(batch_expiry_q)
        if require_positive:
            qs = qs.filter(purchase_price__gt=0)
        if store_filter:
            store_bids = Inventory.objects.filter(
                product=target, batch__isnull=False, **store_filter
            ).values_list('batch_id', flat=True)
            matched = qs.filter(id__in=store_bids).select_related('vendor').order_by('-created_at').first()
            if matched:
                return matched
            assigned_bids = Inventory.objects.filter(
                product=target, batch__isnull=False
            ).values_list('batch_id', flat=True)
            qs = qs.exclude(id__in=assigned_bids)
        return qs.select_related('vendor').order_by('-created_at').first()

    req_qty = Decimal(str(qty or '1.000'))
    if req_qty <= Decimal('0.000'):
        req_qty = Decimal('1.000')

    # 2. Check active store inventory layers for own product (FIFO / FEFO Multi-Batch Allocation)
    own_inv_qs = list(
        Inventory.objects.filter(
            product=product, batch__isnull=False, on_hand__gt=0, **store_filter
        )
        .filter(inv_expiry_q)
        .select_related('batch', 'vendor', 'batch__vendor')
        .order_by(F('batch__expiry_date').asc(nulls_last=True), F('batch__created_at').asc(nulls_last=True))
    )

    if own_inv_qs:
        total_cost = Decimal('0.00')
        rem = req_qty
        first_inv = own_inv_qs[0]
        last_batch = None
        for inv in own_inv_qs:
            if rem <= Decimal('0.000'):
                break
            if inv.batch and inv.batch.purchase_price and inv.batch.purchase_price > 0:
                take = min(inv.on_hand, rem)
                total_cost += take * Decimal(str(inv.batch.purchase_price))
                rem -= take
                last_batch = inv.batch

        if rem > Decimal('0.000'):
            fallback_unit_price = last_batch.purchase_price if last_batch else None
            if not fallback_unit_price:
                lb = _get_latest_batch(product, require_positive=True)
                if lb:
                    fallback_unit_price = lb.purchase_price
            if fallback_unit_price and Decimal(str(fallback_unit_price)) > 0:
                total_cost += rem * Decimal(str(fallback_unit_price))
                rem = Decimal('0.000')

        if total_cost > Decimal('0.00'):
            unit_cost = (total_cost / req_qty).quantize(Decimal('0.01'))
            return unit_cost, first_inv, None

    # 3. Check active store inventory layers for parent product (loose commodity variant)
    if parent:
        parent_inv_qs = list(
            Inventory.objects.filter(
                product=parent, batch__isnull=False, on_hand__gt=0, **store_filter
            )
            .filter(inv_expiry_q)
            .select_related('batch', 'vendor', 'batch__vendor')
            .order_by(F('batch__expiry_date').asc(nulls_last=True), F('batch__created_at').asc(nulls_last=True))
        )
        if parent_inv_qs:
            first_inv = parent_inv_qs[0]
            needed_parent_weight = (req_qty * ratio).quantize(Decimal('0.00000001'))
            total_parent_cost = Decimal('0.00')
            rem_weight = needed_parent_weight
            last_batch = None
            for inv in parent_inv_qs:
                if rem_weight <= Decimal('0.000'):
                    break
                if inv.batch and inv.batch.purchase_price and inv.batch.purchase_price > 0:
                    take = min(inv.on_hand, rem_weight)
                    total_parent_cost += take * Decimal(str(inv.batch.purchase_price))
                    rem_weight -= take
                    last_batch = inv.batch

            if rem_weight > Decimal('0.000'):
                fallback_unit_price = last_batch.purchase_price if last_batch else None
                if not fallback_unit_price:
                    lb = _get_latest_batch(parent, require_positive=True)
                    if lb:
                        fallback_unit_price = lb.purchase_price
                if fallback_unit_price and Decimal(str(fallback_unit_price)) > 0:
                    total_parent_cost += rem_weight * Decimal(str(fallback_unit_price))
                    rem_weight = Decimal('0.000')

            if total_parent_cost > Decimal('0.00'):
                unit_cost = (total_parent_cost / req_qty).quantize(Decimal('0.01'))
                return unit_cost, first_inv, None

    # 4. Fallback to latest catalog batches if no active store inventory exists
    own_batch = _get_latest_batch(product, require_positive=True)
    if own_batch:
        return Decimal(str(own_batch.purchase_price)).quantize(Decimal('0.01')), None, own_batch

    parent_batch = _get_latest_batch(parent, require_positive=True) if parent else None
    if parent_batch:
        cost = (Decimal(str(parent_batch.purchase_price)) * ratio).quantize(Decimal('0.01'))
        return cost, None, parent_batch

    fallback_batch = _get_latest_batch(parent or product, require_positive=False)
    return Decimal('0.00'), None, fallback_batch


def get_pos_cost_map(products, selling_prices_by_id=None, store=None, return_batches=False):
    """
    Bulk-resolve estimated POS cost_price (float) and active FIFO batch layers for products and variants.
    Uses live unexpired batch purchase_price first and falls back to 85% of selling_price.
    If return_batches=True, returns (cost_map, batches_map).
    """
    prod_list = [p for p in (products or []) if p is not None]
    if not prod_list:
        return ({}, {}) if return_batches else {}

    all_target_ids = set()
    ratio_cache = {}
    for p in prod_list:
        all_target_ids.add(p.id)
        ratio, parent = get_product_weight_ratio(p)
        ratio_cache[p.id] = (ratio, parent)
        if parent:
            all_target_ids.add(parent.id)

    today_date = timezone.now().date()
    store_filter = {'store_id': store.id if hasattr(store, 'id') else store} if store else {}

    active_cost_by_pid = {}
    active_batches_by_pid = defaultdict(list)
    inv_qs = (
        Inventory.objects.filter(
            product_id__in=all_target_ids,
            batch__isnull=False,
            batch__purchase_price__gt=0,
            on_hand__gt=0,
            **store_filter,
        )
        .filter(Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today_date))
        .select_related('batch')
        .order_by(F('batch__expiry_date').asc(nulls_last=True), F('batch__created_at').asc(nulls_last=True))
    )
    for inv in inv_qs:
        active_cost_by_pid.setdefault(inv.product_id, inv.batch.purchase_price)
        active_batches_by_pid[inv.product_id].append({
            'batch_id': inv.batch.id,
            'batch_number': inv.batch.batch_number,
            'cost_price': float(inv.batch.purchase_price),
            'mrp': float(inv.batch.mrp or 0),
            'selling_price': float(inv.batch.selling_price) if inv.batch.selling_price else None,
            'stock': float(inv.on_hand),
            'expiry_date': inv.batch.expiry_date.strftime('%Y-%m-%d') if inv.batch.expiry_date else None,
        })

    latest_cost_by_pid = {}
    batch_qs = (
        InventoryBatch.objects.filter(product_id__in=all_target_ids, purchase_price__gt=0)
        .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today_date))
        .order_by('-created_at')
    )
    for b in batch_qs:
        latest_cost_by_pid.setdefault(b.product_id, b.purchase_price)

    prices_map = selling_prices_by_id or {}
    cost_map = {}
    batches_map = {}
    for p in prod_list:
        ratio, parent = ratio_cache[p.id]
        raw_cost = None
        factor = Decimal('1.000')

        if p.id in active_cost_by_pid:
            raw_cost = active_cost_by_pid[p.id]
        elif parent and parent.id in active_cost_by_pid:
            raw_cost = active_cost_by_pid[parent.id]
            factor = ratio
        elif p.id in latest_cost_by_pid:
            raw_cost = latest_cost_by_pid[p.id]
        elif parent and parent.id in latest_cost_by_pid:
            raw_cost = latest_cost_by_pid[parent.id]
            factor = ratio

        if raw_cost and Decimal(str(raw_cost)) > 0:
            cost_map[p.id] = float((Decimal(str(raw_cost)) * factor).quantize(Decimal('0.01')))
        else:
            sp = float(prices_map.get(p.id, 0) or 0)
            cost_map[p.id] = round(sp * 0.85, 2)

        if return_batches:
            if p.id in active_batches_by_pid:
                batches_map[p.id] = list(active_batches_by_pid[p.id])
            elif parent and parent.id in active_batches_by_pid:
                parent_layers = []
                r_float = float(ratio)
                for b in active_batches_by_pid[parent.id]:
                    parent_layers.append({
                        'batch_id': b['batch_id'],
                        'batch_number': b['batch_number'],
                        'cost_price': round(b['cost_price'] * r_float, 2),
                        'stock': round(b['stock'] / r_float, 3) if r_float > 0 else 0,
                        'expiry_date': b['expiry_date'],
                    })
                batches_map[p.id] = parent_layers
            else:
                batches_map[p.id] = []

    if return_batches:
        return cost_map, batches_map
    return cost_map


def get_available_stock(product, store=None, lock=False, allow_fractional=None):
    """
    Returns total available stock across all unexpired batches/stores for a product.
    Returns Decimal for loose/fractional items (so 0.75 kg is never truncated to 0!),
    and int for discrete unit products.
    """
    from django.db.models import Sum
    today = timezone.now().date()
    is_loose = bool(getattr(product, 'is_loose_item', False)) if allow_fractional is None else bool(allow_fractional)

    def _db_available(qs):
        """Sum max(0, on_hand - reserved - quarantined) excluding DMG bins, honoring row locks when requested."""
        unexpired_qs = qs.filter(
            Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today)
        ).exclude(bin__shelf__rack__zone__code__iexact='DMG')
        if lock:
            rows = list(unexpired_qs.select_for_update(of=('self',)))
            return sum(
                (max(Decimal('0.000'), (r.on_hand or Decimal('0.000')) - (r.reserved or Decimal('0.000')) - (r.quarantined or Decimal('0.000'))) for r in rows),
                Decimal('0.000'),
            )
        result = unexpired_qs.aggregate(
            total_on_hand=Sum('on_hand'),
            total_reserved=Sum('reserved'),
            total_quarantined=Sum('quarantined'),
        )
        total_on_hand = result['total_on_hand'] or Decimal('0.000')
        total_reserved = result['total_reserved'] or Decimal('0.000')
        total_quarantined = result['total_quarantined'] or Decimal('0.000')
        return max(Decimal('0.000'), total_on_hand - total_reserved - total_quarantined)

    base_qs = Inventory.objects.filter(product=product)
    if store:
        base_qs = base_qs.filter(store=store)

    available = _db_available(base_qs)
    if available > Decimal('0.000'):
        return available.quantize(Decimal('0.001')) if is_loose else int(available)

    # Check parent bulk stock if this is a loose commodity child variant
    ratio, parent = get_product_weight_ratio(product)
    if parent and ratio > Decimal('0.000'):
        p_qs = Inventory.objects.filter(product=parent)
        if store:
            p_qs = p_qs.filter(store=store)
        parent_available = _db_available(p_qs)
        if parent_available > Decimal('0.000'):
            conv = parent_available / ratio
            return conv.quantize(Decimal('0.001')) if is_loose else int(conv)

    return Decimal('0.000') if is_loose else 0


def reserve_stock(product, qty_to_reserve, store=None, reference_id='ORDER', batch_id=None):
    """
    Reserves stock across available unexpired inventory batches with row locking.
    Prioritizes explicit `batch_id` when specified (multi-MRP selection), then FEFO.
    """
    today = timezone.now().date()
    ratio, parent = get_product_weight_ratio(product)
    requested_qty = Decimal(str(qty_to_reserve)).quantize(Decimal('0.001'))
    if requested_qty <= Decimal('0.000'):
        return

    def _base_qs(prod):
        q = (
            Inventory.objects.filter(product=prod)
            .filter(Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today))
            .exclude(bin__shelf__rack__zone__code__iexact='DMG')
        )
        if store:
            q = q.filter(store=store)
        rows = list(q.select_for_update(of=('self',)).order_by(
            F('batch__expiry_date').asc(nulls_last=True),
            F('batch__created_at').asc(nulls_last=True),
        ))
        if batch_id:
            try:
                bid = int(batch_id)
                rows.sort(key=lambda r: (0 if r.batch_id == bid else 1))
            except (TypeError, ValueError):
                pass
        return rows

    remaining_to_reserve = requested_qty
    for inv in _base_qs(product):
        if remaining_to_reserve <= Decimal('0.000'):
            break
        if inv.available > Decimal('0.000'):
            reserve_amt = min(inv.available, remaining_to_reserve)
            inv.reserved += reserve_amt
            inv.save(update_fields=['reserved'])
            StockMovement.objects.create(
                inventory=inv,
                movement_type='ADJUSTMENT',
                quantity=Decimal('0.000'),  # reservation doesn't change on_hand
                reference_id=f'RESERVE_{reference_id}',
            )
            remaining_to_reserve -= reserve_amt

    if remaining_to_reserve > Decimal('0.000') and parent and ratio > Decimal('0.000'):
        parent_remaining = (remaining_to_reserve * ratio).quantize(Decimal('0.001'))
        for inv in _base_qs(parent):
            if parent_remaining <= Decimal('0.000'):
                break
            if inv.available > Decimal('0.000'):
                reserve_amt = min(inv.available, parent_remaining)
                inv.reserved += reserve_amt
                inv.save(update_fields=['reserved'])
                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='ADJUSTMENT',
                    quantity=Decimal('0.000'),
                    reference_id=f'RESERVE_{reference_id}',
                )
                parent_remaining -= reserve_amt
        if parent_remaining <= Decimal('0.000'):
            remaining_to_reserve = Decimal('0.000')
        else:
            remaining_to_reserve = (parent_remaining / ratio).quantize(Decimal('0.001'))

    if remaining_to_reserve > Decimal('0.000'):
        raise ValueError(f'Insufficient sellable stock to reserve for {product.name}.')


def release_stock(product, qty_to_release, store=None, reference_id='CANCEL'):
    """
    Releases reserved stock back to available (on_hand).
    If the product is a child variant of a bulk loose commodity, also releases proportional
    bulk weight (qty * ratio) on the parent product's inventory when needed.
    """
    ratio, parent = get_product_weight_ratio(product)
    requested_qty = Decimal(str(qty_to_release)).quantize(Decimal('0.001'))
    if requested_qty <= Decimal('0.000'):
        return

    def _release_qs(prod):
        q = Inventory.objects.filter(product=prod, reserved__gt=0)
        if store:
            q = q.filter(store=store)
        return q.select_for_update(of=('self',)).order_by(
            F('batch__expiry_date').asc(nulls_last=True),
            F('batch__created_at').asc(nulls_last=True),
        )

    remaining_to_release = requested_qty
    for inv in list(_release_qs(product)):
        if remaining_to_release <= Decimal('0.000'):
            break
        release_amt = min(inv.reserved, remaining_to_release)
        inv.reserved -= release_amt
        inv.save(update_fields=['reserved'])
        StockMovement.objects.create(
            inventory=inv,
            movement_type='ADJUSTMENT',
            quantity=Decimal('0.000'),  # release doesn't change on_hand
            reference_id=f'RELEASE_{reference_id}',
        )
        remaining_to_release -= release_amt

    if remaining_to_release > Decimal('0.000') and parent and ratio > Decimal('0.000'):
        parent_remaining = (remaining_to_release * ratio).quantize(Decimal('0.001'))
        for inv in list(_release_qs(parent)):
            if parent_remaining <= Decimal('0.000'):
                break
            release_amt = min(inv.reserved, parent_remaining)
            inv.reserved -= release_amt
            inv.save(update_fields=['reserved'])
            StockMovement.objects.create(
                inventory=inv,
                movement_type='ADJUSTMENT',
                quantity=Decimal('0.000'),
                reference_id=f'RELEASE_{reference_id}',
            )
            parent_remaining -= release_amt


def handle_pick_adjustment(product, picked_qty, is_short_pick=False, short_qty=0, picked_from_bin=None, store=None, reference_id='PICK', batch_id=None):
    """
    Adjusts stock based on actual pick.
    Excludes damaged quarantine bins (DMG) and expired batches from sellable deductions,
    prioritizes explicit `batch_id` when specified, and never violates quarantined stock.
    """
    today = timezone.now().date()
    ratio, parent = get_product_weight_ratio(product)
    
    qs = Inventory.objects.filter(product=product).filter(
        Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today)
    ).exclude(bin__shelf__rack__zone__code__iexact='DMG')
    if store:
        qs = qs.filter(store=store)
        
    has_inventory = qs.filter(Q(on_hand__gt=F('quarantined')) | Q(reserved__gt=0)).exists()
    
    if not has_inventory and parent:
        weight_factor = ratio
        qs = Inventory.objects.filter(product=parent).filter(
            Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today)
        ).exclude(bin__shelf__rack__zone__code__iexact='DMG')
        if store:
            qs = qs.filter(store=store)
    else:
        weight_factor = Decimal('1.000')

    qs = qs.select_for_update(of=('self',)).order_by(F('batch__expiry_date').asc(nulls_last=True), F('batch__created_at').asc(nulls_last=True))
    inventories = list(qs)
    if batch_id:
        try:
            bid = int(batch_id)
            inventories.sort(key=lambda r: (0 if r.batch_id == bid else 1))
        except (TypeError, ValueError):
            pass

    # 1. Deduct picked quantity from unquarantined on_hand & reserved
    actual_picked_qty = (Decimal(str(picked_qty)) * weight_factor).quantize(Decimal('0.001'))
    qty_to_deduct = actual_picked_qty
    reserved_released = Decimal('0.000')
    
    # Try deducting from the exact bin first if provided
    if picked_from_bin:
        for inv in inventories:
            if inv.bin and inv.bin.barcode == picked_from_bin and qty_to_deduct > Decimal('0.000'):
                non_quarantined = max(Decimal('0.000'), (inv.on_hand or Decimal('0.000')) - (inv.quarantined or Decimal('0.000')))
                deduct = min(non_quarantined, qty_to_deduct)
                if deduct > Decimal('0.000'):
                    deduct_res = min(inv.reserved, max(Decimal('0.000'), actual_picked_qty - reserved_released))
                    inv.reserved -= deduct_res
                    reserved_released += deduct_res
                    inv.on_hand -= deduct
                    inv.save(update_fields=['reserved', 'on_hand'])
                    bin_ref = inv.bin.barcode if inv.bin else 'UNASSIGNED'
                    StockMovement.objects.create(
                        inventory=inv,
                        movement_type='PICKING',
                        quantity=-deduct,
                        reference_id=f'PICK_{reference_id}_BIN_{bin_ref}'
                    )
                    qty_to_deduct -= deduct

    # Deduct remaining from remaining unexpired bins
    for inv in inventories:
        if qty_to_deduct <= Decimal('0.000'):
            break
        non_quarantined = max(Decimal('0.000'), (inv.on_hand or Decimal('0.000')) - (inv.quarantined or Decimal('0.000')))
        if non_quarantined > Decimal('0.000'):
            deduct = min(non_quarantined, qty_to_deduct)
            deduct_res = min(inv.reserved, max(Decimal('0.000'), actual_picked_qty - reserved_released))
            inv.reserved -= deduct_res
            reserved_released += deduct_res
            inv.on_hand -= deduct
            inv.save(update_fields=['reserved', 'on_hand'])
            bin_ref = inv.bin.barcode if inv.bin else 'UNASSIGNED'
            StockMovement.objects.create(
                inventory=inv,
                movement_type='PICKING',
                quantity=-deduct,
                reference_id=f'PICK_{reference_id}_BIN_{bin_ref}'
            )
            qty_to_deduct -= deduct

    # Release any leftover reserved quantity from sibling bins if alternate bin stock was picked
    remaining_reserved = max(Decimal('0.000'), actual_picked_qty - reserved_released)
    if remaining_reserved > Decimal('0.000'):
        for inv in inventories:
            if remaining_reserved <= Decimal('0.000'):
                break
            if inv.reserved > Decimal('0.000'):
                rel = min(inv.reserved, remaining_reserved)
                inv.reserved -= rel
                inv.save(update_fields=['reserved'])
                remaining_reserved -= rel

    # 2. If short pick, remove missing reserved units safely without wiping quarantined stock
    if is_short_pick and short_qty > 0:
        actual_short_qty = (Decimal(str(short_qty)) * weight_factor).quantize(Decimal('0.001'))
        qty_missing = actual_short_qty
        for inv in inventories:
            if qty_missing <= Decimal('0.000'):
                break
            non_quarantined = max(Decimal('0.000'), (inv.on_hand or Decimal('0.000')) - (inv.quarantined or Decimal('0.000')))
            if inv.reserved > Decimal('0.000') and non_quarantined > Decimal('0.000'):
                missing = min(inv.reserved, non_quarantined, qty_missing)
                inv.reserved -= missing
                inv.on_hand -= missing
                inv.save(update_fields=['reserved', 'on_hand'])
                bin_ref = inv.bin.barcode if inv.bin else 'UNASSIGNED'
                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='DAMAGE',
                    quantity=-missing,
                    reference_id=f'SHORT_PICK_{reference_id}_BIN_{bin_ref}',
                )
                qty_missing -= missing
