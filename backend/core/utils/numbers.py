from decimal import Decimal


def safe_decimal(val, default=Decimal('0.00')):
    """Convert value to Decimal safely, returning default on empty or invalid input."""
    if val is None:
        return default
    val_str = str(val).strip()
    if not val_str:
        return default
    try:
        return Decimal(val_str)
    except Exception:
        return default
