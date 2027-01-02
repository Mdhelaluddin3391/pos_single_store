"""GS1 Variable-Weight EAN-13 Barcode Utilities (Supermarket / Weighing Scale standard).

Format (13 digits):
  PP  IIIII  WWWWW  C
  - PP     : 2-digit prefix (default '20' for weight in grams; configurable in Settings)
  - IIIII  : 5-digit item PLU code (deterministic from item id if not overridden)
  - WWWWW  : 5-digit weight in grams/ml (e.g. 00010 = 10g, 00750 = 750g, 01000 = 1kg)
             or count in pcs for discrete loose items like eggs (e.g. 00012 = 12 pcs)
  - C      : Standard GS1 EAN-13 check digit

100% pure Python — works identically on Windows, Linux, and macOS.
"""
from __future__ import annotations

# Standard quick-select presets for weight/volume loose items (grams / ml)
WEIGHT_PRESETS_G: tuple[tuple[str, float], ...] = (
    ("20g", 0.020),
    ("50g", 0.050),
    ("100g", 0.100),
    ("150g", 0.150),
    ("200g", 0.200),
    ("250g", 0.250),
    ("500g", 0.500),
    ("1 kg", 1.000),
)

# Standard quick-select presets for piece-based loose items (e.g. Eggs)
PIECE_PRESETS: tuple[tuple[str, float], ...] = (
    ("1 pc", 1.0),
    ("2 pcs", 2.0),
    ("6 pcs", 6.0),
    ("12 pcs", 12.0),
    ("30 pcs", 30.0),
)


def is_piece_unit(unit: str | None) -> bool:
    u = str(unit or "").strip().lower()
    return u in ("pc", "pcs", "piece", "pieces", "egg", "eggs", "unit", "units", "pack", "pkt")


def is_dozen_unit(unit: str | None) -> bool:
    u = str(unit or "").strip().lower()
    return u in ("dozen", "doz", "dz")


def is_gram_or_ml_unit(unit: str | None) -> bool:
    """True when the product's base unit is ALREADY grams/millilitres (do NOT multiply by 1000!)."""
    u = str(unit or "").strip().lower()
    return u in ("g", "gm", "gms", "gram", "grams", "ml", "milliliter", "millilitre")


def get_presets_for_unit(unit: str | None) -> tuple[tuple[str, float], ...]:
    u = str(unit or "").strip().lower()
    if is_dozen_unit(u):
        return (
            ("¼ doz (3)", 0.25),
            ("½ doz (6)", 0.50),
            ("1 doz (12)", 1.00),
            ("2 doz (24)", 2.00),
        )
    if is_piece_unit(u):
        return PIECE_PRESETS
    if is_gram_or_ml_unit(u):
        sfx = "ml" if "ml" in u or "milli" in u else "g"
        return (
            (f"50{sfx}", 50.0),
            (f"100{sfx}", 100.0),
            (f"250{sfx}", 250.0),
            (f"500{sfx}", 500.0),
            (f"1000{sfx}", 1000.0),
        )
    if u in ("l", "ltr", "litre", "liter"):
        return (
            ("50ml", 0.050),
            ("100ml", 0.100),
            ("250ml", 0.250),
            ("500ml", 0.500),
            ("1 L", 1.000),
            ("2 L", 2.000),
        )
    return WEIGHT_PRESETS_G


def format_preset_qty(qty: float, unit: str | None) -> str:
    u = str(unit or "kg").strip().lower()
    if is_dozen_unit(u):
        return f"{qty:g} doz ({int(round(qty * 12))} pcs)"
    if is_piece_unit(u):
        n = int(round(qty))
        return f"{n} pc" if n == 1 else f"{n} pcs"
    if is_gram_or_ml_unit(u):
        sfx = "ml" if "ml" in u or "milli" in u else "g"
        return f"{qty:g}{sfx}"
    if u in ("l", "ltr", "litre", "liter"):
        return f"{int(round(qty * 1000))}ml" if qty < 1.0 else f"{qty:g} L"
    return f"{int(round(qty * 1000))}g" if qty < 1.0 else f"{qty:g} kg"


def ean13_check_digit(first12: str) -> str:
    if len(first12) != 12 or not first12.isdigit():
        raise ValueError("Expected 12 numeric digits for EAN-13 check digit.")
    total = sum(int(ch) * (3 if i % 2 else 1) for i, ch in enumerate(first12))
    return str((10 - (total % 10)) % 10)


def plu_for_item(item: dict) -> int:
    """Deterministic 5-digit PLU code (1..99999) for a loose item."""
    raw = item.get("plu_code")
    if raw is not None and str(raw).strip().isdigit():
        val = int(str(raw).strip())
        if 1 <= val <= 99999:
            return val
    iid = item.get("pos_item_id") or item.get("id") or 1
    try:
        num = int(str(iid))
    except (TypeError, ValueError):
        num = sum(ord(c) for c in str(iid))
    return max(1, num % 99999)


def build_weight_ean13(plu: int, qty_in_base_unit: float, unit: str = "kg", prefix: str = "20") -> str:
    """Encode (plu, qty) into a valid 13-digit GS1 EAN-13 barcode.

    For kg/L items, qty is converted to integer grams/ml (e.g. 0.750 kg -> 00750).
    For piece items (eggs), qty is integer count (e.g. 12 -> 00012).
    """
    pref = "".join(ch for ch in str(prefix or "20") if ch.isdigit())[:2].zfill(2)
    plu_val = max(1, min(99999, int(plu)))
    if is_piece_unit(unit) or is_gram_or_ml_unit(unit):
        encoded = max(1, min(99999, int(round(float(qty_in_base_unit)))))
    elif is_dozen_unit(unit):
        encoded = max(1, min(99999, int(round(float(qty_in_base_unit) * 12.0))))
    else:
        encoded = max(1, min(99999, int(round(float(qty_in_base_unit) * 1000.0))))
    body12 = f"{pref}{plu_val:05d}{encoded:05d}"
    return body12 + ean13_check_digit(body12)


def parse_weight_ean13(code: str, prefix: str = "20") -> tuple[int, int] | None:
    """Parse a 13-digit GS1 variable-weight barcode.

    Returns (plu_int, raw_encoded_int) if valid prefix & checksum match, else None.
    Caller converts raw_encoded_int -> raw/1000.0 for kg/L or raw for pcs!
    """
    raw = str(code or "").strip()
    pref = "".join(ch for ch in str(prefix or "20") if ch.isdigit())[:2].zfill(2)
    if len(raw) != 13 or not raw.isdigit():
        return None
    if not raw.startswith(pref):
        return None
    if ean13_check_digit(raw[:12]) != raw[12]:
        return None
    plu_val = int(raw[2:7])
    encoded = int(raw[7:12])
    if plu_val <= 0 or encoded <= 0:
        return None
    return plu_val, encoded
