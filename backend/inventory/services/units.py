import logging
from decimal import Decimal

logger = logging.getLogger(__name__)


def parse_weight_to_grams(net_quantity, unit):
    """
    Normalizes a product's net_quantity and unit into grams (or ml equivalent).
    Returns Decimal in grams.
    """
    try:
        qty = Decimal(str(net_quantity or 0))
    except Exception:
        return Decimal('0.000')
        
    u = str(unit or 'g').strip().lower()
    if u in ['kg', 'kgs', 'kilogram', 'kilograms', 'l', 'ltr', 'liter', 'liters', 'litre', 'litres']:
        return qty * Decimal('1000')
    elif u in ['g', 'gm', 'gms', 'gram', 'grams', 'ml', 'milliliter', 'milliliters']:
        return qty
    return qty


def get_product_weight_ratio(product):
    """
    Calculates the weight ratio of a child variant relative to its parent loose commodity.
    Example:
      If parent is 1 kg (1000g) and child variant is 50g:
      Ratio = 50 / 1000 = Decimal('0.050')
      If child variant is 500g:
      Ratio = 500 / 1000 = Decimal('0.500')
      If product has no parent, returns (Decimal('1.000'), None)
    Returns:
      (ratio, parent_product)
    """
    parent = getattr(product, 'parent_product', None)
    if not parent and getattr(product, 'parent_product_id', None):
        from catalog.models import Product
        try:
            parent = Product.objects.get(id=product.parent_product_id)
        except Product.DoesNotExist:
            parent = None

    if not parent:
        return Decimal('1.000'), None
    if not (getattr(parent, 'is_loose_item', False) or getattr(product, 'is_loose_item', False)):
        return Decimal('1.000'), None
        
    child_grams = parse_weight_to_grams(product.net_quantity, product.unit)
    parent_grams = parse_weight_to_grams(parent.net_quantity, parent.unit)
    
    if parent_grams > Decimal('0.000') and child_grams > Decimal('0.000'):
        ratio = (child_grams / parent_grams).quantize(Decimal('0.00000001'))
        return ratio, parent
        
    return Decimal('1.000'), parent
