import logging
from decimal import Decimal
from django.db.models import F
from django.utils import timezone
from ..models import Inventory, InventoryBatch, StockMovement

logger = logging.getLogger(__name__)


def calculate_expiry_from_mfg(manufacture_date, shelf_life_val, shelf_life_unit='months'):
    """
    Calculates the expiry date given a manufacture date and shelf life.
    shelf_life_unit can be 'days', 'months', or 'years'.
    Returns a datetime.date object or None.
    """
    if not manufacture_date or not shelf_life_val:
        return None
    from datetime import datetime, date, timedelta
    from dateutil.relativedelta import relativedelta
    from core.utils.dates import parse_indian_date
    
    if isinstance(manufacture_date, str):
        parsed = parse_indian_date(manufacture_date)
        if not parsed:
            return None
        manufacture_date = parsed
    elif isinstance(manufacture_date, datetime):
        manufacture_date = manufacture_date.date()
            
    try:
        val = int(shelf_life_val)
        if val <= 0:
            return None
        unit = str(shelf_life_unit or 'months').lower()
        if unit in ['day', 'days']:
            return manufacture_date + timedelta(days=val)
        elif unit in ['year', 'years']:
            return manufacture_date + relativedelta(years=val)
        else: # months
            return manufacture_date + relativedelta(months=val)
    except Exception:
        return None


def get_or_create_damaged_bin(store):
    """Return or create the store's dedicated DMG quarantine bin."""
    from warehouse.models import Zone, Rack, Shelf, Bin
    zone, _ = Zone.objects.get_or_create(
        store=store,
        code='DMG',
        defaults={'name': 'Damaged Quarantine Area'},
    )
    rack, _ = Rack.objects.get_or_create(zone=zone, rack_number=1)
    shelf, _ = Shelf.objects.get_or_create(rack=rack, shelf_code='A', defaults={'level': 1})
    bin_obj, _ = Bin.objects.get_or_create(shelf=shelf, bin_number=1)
    return bin_obj


def get_or_create_default_floor_bin(store):
    """Return or create the default floor bin used by stores with bin_tracking_enabled=False."""
    from warehouse.models import Zone, Rack, Shelf, Bin
    zone, _ = Zone.objects.get_or_create(
        store=store,
        code='FLR',
        defaults={'name': 'Main Store Floor'},
    )
    rack, _ = Rack.objects.get_or_create(zone=zone, rack_number=1)
    shelf, _ = Shelf.objects.get_or_create(rack=rack, shelf_code='A', defaults={'level': 1})
    bin_obj, _ = Bin.objects.get_or_create(shelf=shelf, bin_number=1)
    return bin_obj


def sweep_expired_inventory(store_id=None, performed_by=None, reference_prefix='ADMIN_SWEEP_EXPIRED'):
    """
    Remove unreserved expired shelf inventory across expired batches while preserving
    active reserved stock, clearing emptied bin assignments, logging DAMAGE movements,
    and recalculating StoreProduct.expiry_date for affected SKUs.
    """
    from django.db import transaction
    from catalog.models import StoreProduct

    today = timezone.localdate()
    count = Decimal('0.000')

    with transaction.atomic():
        affected_products = set()
        # Single SQL query over expired live inventory rows (eliminates outer loop over all historical expired batches!)
        inv_qs = (
            Inventory.objects.select_for_update(of=('self',))
            .filter(batch__expiry_date__lt=today, on_hand__gt=0)
            .select_related('batch')
        )
        if store_id:
            inv_qs = inv_qs.filter(store_id=store_id)
        for inv in inv_qs:
            safe_to_quarantine = inv.on_hand - inv.reserved - inv.quarantined
            if safe_to_quarantine > 0:
                inv.on_hand -= safe_to_quarantine
                if inv.on_hand == Decimal('0.000') and inv.reserved == Decimal('0.000') and inv.quarantined == Decimal('0.000'):
                    inv.bin = None
                inv.save()
                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='DAMAGE',
                    quantity=-safe_to_quarantine,
                    reference_id=reference_prefix,
                    performed_by=performed_by if getattr(performed_by, 'is_authenticated', False) else None,
                )
                count += safe_to_quarantine
                affected_products.add((inv.store_id, inv.product_id))

        for s_id, p_id in affected_products:
            sp = StoreProduct.objects.filter(store_id=s_id, product_id=p_id).first()
            if sp:
                earliest_active_inv = Inventory.objects.filter(
                    store_id=s_id,
                    product_id=p_id,
                    on_hand__gt=F('quarantined'),
                    batch__expiry_date__isnull=False,
                    batch__expiry_date__gte=today,
                ).select_related('batch').order_by('batch__expiry_date').first()
                sp.expiry_date = earliest_active_inv.batch.expiry_date if earliest_active_inv else None
                sp.save(update_fields=['expiry_date'])

    return count
