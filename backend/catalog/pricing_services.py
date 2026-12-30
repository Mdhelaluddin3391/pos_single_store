from decimal import Decimal
import logging
from django.db import transaction
from inventory.services import parse_weight_to_grams, get_product_weight_ratio

logger = logging.getLogger(__name__)

def get_loose_weight_ratio(child_product, parent_product=None):
    """
    Computes weight ratio of child variant relative to parent product.
    Example: 50g / 1000g = Decimal('0.050')
    """
    if parent_product is not None:
        child_grams = parse_weight_to_grams(child_product.net_quantity, child_product.unit)
        parent_grams = parse_weight_to_grams(parent_product.net_quantity, parent_product.unit)
        if parent_grams <= Decimal('0.000'):
            parent_grams = Decimal('1000.000')
        if child_grams <= Decimal('0.000'):
            return Decimal('1.000')
        return (child_grams / parent_grams).quantize(Decimal('0.001'))

    ratio, _ = get_product_weight_ratio(child_product)
    return ratio


def calculate_child_mrp(parent_mrp, child_product, parent_product=None):
    """
    Calculates proportional MRP for a child variant based on weight ratio.
    """
    try:
        p_mrp = Decimal(str(parent_mrp or 0))
    except Exception:
        return Decimal('0.00')

    if p_mrp <= Decimal('0.00'):
        return Decimal('0.00')

    ratio = get_loose_weight_ratio(child_product, parent_product)
    return (p_mrp * ratio).quantize(Decimal('0.01'))


def calculate_child_store_price(parent_price, child_product, parent_product=None):
    """
    Calculates proportional selling price for a child variant based on weight ratio.
    """
    try:
        p_price = Decimal(str(parent_price or 0))
    except Exception:
        return Decimal('0.00')

    if p_price < Decimal('0.00'):
        return Decimal('0.00')

    ratio = get_loose_weight_ratio(child_product, parent_product)
    return (p_price * ratio).quantize(Decimal('0.01'))


def propagate_parent_mrp_to_variants(parent_product):
    """
    When parent loose product MRP is updated, proportionally divides and updates
    each child variant's MRP:
    child_mrp = round(parent_mrp * (child_grams / parent_grams), 2)
    Also ensures child store selling prices do not exceed new child MRP.
    """
    if not parent_product:
        return []

    # If this is a child variant, do not propagate upwards or sideways
    if getattr(parent_product, 'parent_product_id', None) is not None:
        return []

    # Check if this product has child variants
    variants = parent_product.variants.all()
    if not variants.exists():
        return []

    try:
        p_mrp = Decimal(str(parent_product.mrp or 0))
    except Exception:
        return []

    if p_mrp <= Decimal('0.00'):
        return []

    from catalog.models import StoreProduct

    updated_variants = []
    with transaction.atomic():
        for child in variants:
            child_mrp = calculate_child_mrp(p_mrp, child, parent_product)
            if child.mrp != child_mrp:
                child.mrp = child_mrp
                child.save(update_fields=['mrp'])

            # Clamp store products if selling price exceeds newly lowered MRP
            child_store_prods = StoreProduct.objects.filter(product=child)
            for sp in child_store_prods:
                if sp.price > child_mrp:
                    sp.price = child_mrp
                    if sp.discount:
                        sp.discount = ""
                    sp.save(update_fields=['price', 'discount'])

            updated_variants.append({
                'id': child.id,
                'name': child.name,
                'weight': child.weight,
                'mrp': float(child.mrp)
            })

    return updated_variants


def propagate_parent_store_price_to_variants(parent_store_product):
    """
    When parent loose product selling price is updated for a store, proportionally
    divides and updates each child variant's StoreProduct selling price in that store:
    child_price = round(parent_price * (child_grams / parent_grams), 2)
    Recalculates child discount percentages relative to child MRP.
    """
    if not parent_store_product or not parent_store_product.product:
        return []

    parent_product = parent_store_product.product

    # Only propagate if this is a parent product (has variants and no parent_product itself)
    if getattr(parent_product, 'parent_product_id', None) is not None:
        return []

    variants = parent_product.variants.all()
    if not variants.exists():
        return []

    try:
        p_price = Decimal(str(parent_store_product.price or 0))
    except Exception:
        return []

    if p_price < Decimal('0.00'):
        return []

    from catalog.models import StoreProduct

    store = parent_store_product.store
    updated_store_products = []

    with transaction.atomic():
        for child in variants:
            child_price = calculate_child_store_price(p_price, child, parent_product)
            
            # Clamp selling price to child MRP if set
            if child.mrp and child.mrp > Decimal('0.00') and child_price > child.mrp:
                child_price = child.mrp

            child_sp, _ = StoreProduct.objects.get_or_create(
                store=store,
                product=child,
                defaults={
                    'is_active': parent_store_product.is_active,
                    'price': child_price,
                    'expiry_date': parent_store_product.expiry_date
                }
            )

            child_sp.price = child_price
            child_sp.is_active = bool(
                parent_store_product.is_active
                and getattr(child, 'sku_status', 'LIVE') == 'LIVE'
                and getattr(child, 'is_active', True)
            )

            # Recalculate discount
            if child.mrp and child.mrp > Decimal('0.00'):
                if child.mrp > child_price:
                    pct = round(((child.mrp - child_price) / child.mrp) * Decimal('100'))
                    child_sp.discount = f"{pct}% OFF" if pct > 0 else ""
                else:
                    child_sp.discount = ""
            else:
                child_sp.discount = ""

            update_fields = ['price', 'discount', 'is_active']
            if parent_store_product.expiry_date and not child_sp.expiry_date:
                child_sp.expiry_date = parent_store_product.expiry_date
                update_fields.append('expiry_date')

            child_sp.save(update_fields=update_fields)

            updated_store_products.append({
                'store_product_id': child_sp.id,
                'product_id': child.id,
                'weight': child.weight,
                'price': float(child_sp.price),
                'discount': child_sp.discount
            })

    return updated_store_products


def resolve_store_product_and_price(product, store=None, fallback_any_store=True, create_child_if_live=False):
    """
    Resolve StoreProduct and effective selling price for `product` (supporting child
    loose-weight variants that inherit pricing & status from their parent StoreProduct).
    Does not write to the database unless `create_child_if_live=True` and both
    `product` and its parent store listing are active/LIVE.

    Returns:
        (wp_or_parent_wp, effective_price: Decimal, is_active_in_store: bool)
    """
    from .models import StoreProduct

    store_id = getattr(store, 'id', store)
    wp = None

    if store_id:
        wp = StoreProduct.objects.filter(product=product, store_id=store_id).first()
        if not wp and getattr(product, 'parent_product_id', None):
            parent_wp = StoreProduct.objects.filter(
                product_id=product.parent_product_id, store_id=store_id
            ).first()
            if parent_wp:
                c_price = calculate_child_store_price(
                    parent_wp.price, product, getattr(product, 'parent_product', None)
                )
                if create_child_if_live and parent_wp.is_active and product.sku_status == 'LIVE' and product.is_active:
                    wp, _ = StoreProduct.objects.get_or_create(
                        product=product,
                        store_id=store_id,
                        defaults={
                            'is_active': parent_wp.is_active,
                            'price': c_price or product.mrp or parent_wp.price,
                            'expiry_date': parent_wp.expiry_date,
                        }
                    )
                else:
                    wp = parent_wp

    if not wp and fallback_any_store and not store_id:
        wp = StoreProduct.objects.filter(product=product, is_active=True).exclude(store__store_type='MEGA_STORE').first()
        if not wp and getattr(product, 'parent_product_id', None):
            wp = StoreProduct.objects.filter(product_id=product.parent_product_id, is_active=True).exclude(store__store_type='MEGA_STORE').first()

    if wp and getattr(product, 'parent_product_id', None) and wp.product_id != product.id:
        c_price = calculate_child_store_price(
            wp.price, product, getattr(product, 'parent_product', None)
        )
        effective_price = c_price if (c_price is not None and c_price > 0) else (product.mrp or Decimal('0.00'))
    elif wp and wp.price is not None and wp.price > 0:
        effective_price = wp.price
    else:
        effective_price = product.mrp or Decimal('0.00')

    # If StoreProduct exists for this store, respect its active status.
    # If a specific store was requested and product has no StoreProduct there, it is not active in that store.
    # Otherwise (unscoped global catalog), default to active if master catalog product is LIVE/VERIFIED.
    if wp:
        is_active_in_store = bool(wp.is_active)
    elif store_id:
        is_active_in_store = False
    else:
        is_active_in_store = bool(
            product.is_active and product.sku_status in ('LIVE', 'VERIFIED')
        )
    return wp, Decimal(str(effective_price)), is_active_in_store
