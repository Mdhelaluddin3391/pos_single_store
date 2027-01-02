"""Centralized Store-Type Feature Matrix & Dynamic QR Display Config.

Single source of truth for enabling/disabling modules, tabs, POS payment options,
product fields, and label studios based on the store's Business Type preset —
with per-feature manual overrides stored in Store.terminal_config["features"].
"""
import weakref
from typing import Callable

BUSINESS_PROFILES: tuple[tuple[str, str], ...] = (
    ("GENERAL_GROCERY", "Grocery & Convenience"),
    ("SUPERMARKET", "Supermarket / Hypermarket"),
    ("CLOTHING_APPAREL", "Clothing & Apparel"),
    ("PHARMACY", "Pharmacy / Medical Store"),
    ("ELECTRONICS", "Electronics & Appliances"),
    ("JEWELLERY_OPTICAL", "Jewellery & Optical Boutique"),
    ("FOOTWEAR", "Footwear & Accessories"),
    ("BAKERY_CAFE", "Bakery, Sweets & Dairy"),
)

# (key, label, short description)
FEATURE_DEFS: tuple[tuple[str, str, str], ...] = (
    ("loose_items", "Loose & Weight-Based Items", "Loose & Bulk tab, weight popup at POS, and scale stickers"),
    ("weighing_scale_prefix", "Weighing Scale Barcodes (Prefix 20)", "Decode pre-packed EAN-13 weight stickers directly at POS"),
    ("apparel_hang_tags", "Apparel Hang-Tags Studio", "Size-grid garment hang-tags and wash-care ribbon labels"),
    ("jewellery_dumbbell_tags", "Jewellery & Optical Dumbbell Tags", "Rat-tail 72×10 / 80×12 mm purity, weight & micro-barcode tags"),
    ("size_color_variants", "Size, Color & Style Notes", "Garment size/color/style helper fields in Product Master"),
    ("batch_expiry", "Batch & Expiry Tracking", "Expiry & Batches alerts tab in Inventory & GRN"),
    ("bin_tracking", "Rack / Bin Location Tracking", "Put-Away Queue tab and Bin & Rack label printing"),
    ("serial_warranty", "Serial / IMEI & Warranty Mode", "Optional serial/IMEI & warranty note during POS checkout"),
    ("pharmacy_rx", "Prescription / Schedule H Mode", "Optional doctor/patient Rx reference note at POS checkout"),
    ("pay_later_credit", "Customer Pay Later (Credit)", "Pay Later mode at POS and Credit & Limits tab in Customers"),
    ("pos_cheque", "Cheque Payment Mode", "Cheque button and Split cheque input inside POS"),
    ("require_customer_phone", "Require Customer Mobile on All Bills", "Make 10-digit mobile mandatory on Cash/UPI/Card bills (Pay Later is always mandatory)"),
    ("require_customer_name", "Require Customer Name on All Bills", "Make customer name mandatory on Cash/UPI/Card bills (Pay Later is always mandatory)"),
    ("loyalty_offers", "Loyalty & Promotional Offers", "Milestone rewards, discount slabs, and gift banners at POS"),
    ("auto_reorder", "Auto-Reorder Suggestions", "Low-stock supplier grouping and 1-click PO generation"),
    ("consignment_partners", "Consignment Partners (Commission Sales)", "Enable Partner Payouts & Commission tab in Suppliers & POs for commission-based partner stock"),
    ("use_categories", "Product Categories", "Category picker in Products, Categories manager tab, and Category sales metrics in Reports"),
    ("use_brands", "Product Brands", "Brand picker in Products, Brands manager tab, and Brand margin metrics in Reports"),
)

FEATURE_KEYS: tuple[str, ...] = tuple(k for k, _lbl, _desc in FEATURE_DEFS)

PROFILE_PRESETS: dict[str, dict[str, bool]] = {
    "GENERAL_GROCERY": {
        "loose_items": True,
        "weighing_scale_prefix": True,
        "apparel_hang_tags": False,
        "size_color_variants": False,
        "batch_expiry": True,
        "bin_tracking": False,
        "serial_warranty": False,
        "pharmacy_rx": False,
        "pay_later_credit": True,
        "pos_cheque": True,
        "require_customer_phone": False,
        "require_customer_name": False,
        "loyalty_offers": True,
        "auto_reorder": True,
        "consignment_partners": False,
        "use_categories": True,
        "use_brands": True,
    },
    "SUPERMARKET": {
        "loose_items": True,
        "weighing_scale_prefix": True,
        "apparel_hang_tags": False,
        "size_color_variants": False,
        "batch_expiry": True,
        "bin_tracking": True,
        "serial_warranty": False,
        "pharmacy_rx": False,
        "pay_later_credit": True,
        "pos_cheque": True,
        "require_customer_phone": False,
        "require_customer_name": False,
        "loyalty_offers": True,
        "auto_reorder": True,
        "consignment_partners": False,
        "use_categories": True,
        "use_brands": True,
    },
    "CLOTHING_APPAREL": {
        "loose_items": False,
        "weighing_scale_prefix": False,
        "apparel_hang_tags": True,
        "size_color_variants": True,
        "batch_expiry": False,
        "bin_tracking": True,
        "serial_warranty": False,
        "pharmacy_rx": False,
        "pay_later_credit": True,
        "pos_cheque": True,
        "require_customer_phone": False,
        "require_customer_name": False,
        "loyalty_offers": True,
        "auto_reorder": True,
        "consignment_partners": False,
        "use_categories": True,
        "use_brands": True,
    },
    "PHARMACY": {
        "loose_items": False,
        "weighing_scale_prefix": False,
        "apparel_hang_tags": False,
        "size_color_variants": False,
        "batch_expiry": True,
        "bin_tracking": True,
        "serial_warranty": False,
        "pharmacy_rx": True,
        "pay_later_credit": True,
        "pos_cheque": True,
        "require_customer_phone": False,
        "require_customer_name": False,
        "loyalty_offers": True,
        "auto_reorder": True,
        "consignment_partners": False,
        "use_categories": True,
        "use_brands": True,
    },
    "ELECTRONICS": {
        "loose_items": False,
        "weighing_scale_prefix": False,
        "apparel_hang_tags": False,
        "jewellery_dumbbell_tags": False,
        "size_color_variants": False,
        "batch_expiry": False,
        "bin_tracking": True,
        "serial_warranty": True,
        "pharmacy_rx": False,
        "pay_later_credit": True,
        "pos_cheque": True,
        "require_customer_phone": False,
        "require_customer_name": False,
        "loyalty_offers": True,
        "auto_reorder": True,
        "consignment_partners": False,
        "use_categories": True,
        "use_brands": True,
    },
    "JEWELLERY_OPTICAL": {
        "loose_items": False,
        "weighing_scale_prefix": False,
        "apparel_hang_tags": False,
        "jewellery_dumbbell_tags": True,
        "size_color_variants": True,
        "batch_expiry": False,
        "bin_tracking": False,
        "serial_warranty": True,
        "pharmacy_rx": False,
        "pay_later_credit": True,
        "pos_cheque": True,
        "require_customer_phone": True,
        "require_customer_name": True,
        "loyalty_offers": True,
        "auto_reorder": False,
        "consignment_partners": False,
        "use_categories": True,
        "use_brands": True,
    },
    "FOOTWEAR": {
        "loose_items": False,
        "weighing_scale_prefix": False,
        "apparel_hang_tags": True,
        "jewellery_dumbbell_tags": False,
        "size_color_variants": True,
        "batch_expiry": False,
        "bin_tracking": True,
        "serial_warranty": False,
        "pharmacy_rx": False,
        "pay_later_credit": True,
        "pos_cheque": True,
        "require_customer_phone": False,
        "require_customer_name": False,
        "loyalty_offers": True,
        "auto_reorder": True,
        "consignment_partners": False,
        "use_categories": True,
        "use_brands": True,
    },
    "BAKERY_CAFE": {
        "loose_items": True,
        "weighing_scale_prefix": True,
        "apparel_hang_tags": False,
        "jewellery_dumbbell_tags": False,
        "size_color_variants": False,
        "batch_expiry": True,
        "bin_tracking": False,
        "serial_warranty": False,
        "pharmacy_rx": False,
        "pay_later_credit": True,
        "pos_cheque": False,
        "require_customer_phone": False,
        "require_customer_name": False,
        "loyalty_offers": True,
        "auto_reorder": True,
        "consignment_partners": False,
        "use_categories": True,
        "use_brands": False,
    },
}

DEFAULT_QR_DISPLAY: dict[str, bool] = {
    "qr_show_pos_popup": True,
    "qr_push_store_app": True,
    "qr_show_customer_window": False,
    "qr_auto_on_split": True,
}


def get_profile_preset(profile: str | None) -> dict[str, bool]:
    key = str(profile or "GENERAL_GROCERY").upper().strip()
    return dict(PROFILE_PRESETS.get(key, PROFILE_PRESETS["GENERAL_GROCERY"]))


def get_profile_label(profile: str | None) -> str:
    key = str(profile or "GENERAL_GROCERY").upper().strip()
    for code, lbl in BUSINESS_PROFILES:
        if code == key:
            return lbl
    return "Grocery & Convenience"


def resolve_features(store_data: dict | None = None, cfg: dict | None = None) -> dict[str, bool]:
    """Compute effective feature booleans: profile preset -> legacy store fields -> explicit overrides."""
    from .config import load_config
    c = cfg if isinstance(cfg, dict) else load_config()
    sd = store_data if isinstance(store_data, dict) else {}
    tcfg = sd.get("terminal_config") if isinstance(sd.get("terminal_config"), dict) else {}

    profile = sd.get("business_profile") or c.get("business_profile") or "GENERAL_GROCERY"
    feats = get_profile_preset(profile)

    # Apply locally cached overrides first (fast instant startup before API returns)
    local_feats = c.get("store_features")
    if isinstance(local_feats, dict):
        for k in FEATURE_KEYS:
            if k in local_feats:
                feats[k] = bool(local_feats[k])

    # Apply legacy top-level flags if server sent store_data without explicit terminal_config["features"]
    explicit = tcfg.get("features") if isinstance(tcfg.get("features"), dict) else {}
    if "bin_tracking" not in explicit and "bin_tracking_enabled" in sd:
        feats["bin_tracking"] = bool(sd.get("bin_tracking_enabled"))
    if "loose_items" not in explicit and ("loose_items_enabled" in tcfg or "loose_billing_mode" in tcfg):
        raw_mode = str(tcfg.get("loose_billing_mode") or "").upper()
        l_on = bool(tcfg.get("loose_items_enabled", False)) or (raw_mode in ("COUNTER_WEIGHT", "PREPACK_BARCODE"))
        feats["loose_items"] = l_on
        if "weighing_scale_prefix" not in explicit:
            feats["weighing_scale_prefix"] = l_on
    if "loyalty_offers" not in explicit and "pos_loyalty_enabled" in sd:
        feats["loyalty_offers"] = bool(sd.get("pos_loyalty_enabled", True))

    # Apply explicit server overrides (highest priority)
    for k in FEATURE_KEYS:
        if k in explicit:
            feats[k] = bool(explicit[k])

    return feats


def get_qr_display_config(store_data: dict | None = None, cfg: dict | None = None) -> dict[str, bool]:
    """Compute effective Dynamic UPI QR display destination flags."""
    from .config import load_config
    c = cfg if isinstance(cfg, dict) else load_config()
    sd = store_data if isinstance(store_data, dict) else {}
    tcfg = sd.get("terminal_config") if isinstance(sd.get("terminal_config"), dict) else {}

    out = dict(DEFAULT_QR_DISPLAY)
    for k in DEFAULT_QR_DISPLAY:
        if k in c:
            out[k] = bool(c[k])
    server_qr = tcfg.get("qr_display")
    if isinstance(server_qr, dict):
        for k in DEFAULT_QR_DISPLAY:
            if k in server_qr:
                out[k] = bool(server_qr[k])
    return out


def persist_store_features_locally(store_data: dict) -> dict[str, bool]:
    """Sync backend Store response into local config cache so every module starts instantaneously."""
    from .config import save_config
    tcfg = store_data.get("terminal_config") if isinstance(store_data.get("terminal_config"), dict) else {}
    profile = str(store_data.get("business_profile") or "GENERAL_GROCERY").upper()
    feats = resolve_features(store_data, cfg={})
    qr_cfg = get_qr_display_config(store_data, cfg={})
    loose_on = bool(feats.get("loose_items"))
    raw_loose_mode = str(tcfg.get("loose_billing_mode") or "").upper()
    if loose_on:
        eff_loose_mode = raw_loose_mode if raw_loose_mode in ("COUNTER_WEIGHT", "PREPACK_BARCODE") else "PREPACK_BARCODE"
    else:
        eff_loose_mode = "OFF"
    save_config({
        "business_profile": profile,
        "store_features": feats,
        "loose_items_enabled": loose_on,
        "loose_billing_mode": eff_loose_mode,
        "weight_barcode_prefix": str(tcfg.get("weight_barcode_prefix") or "20"),
        **qr_cfg,
    })
    return feats


# Leak-free WeakMethod pub/sub so closed Qt widgets are garbage-collected immediately
# while already-open windows update live when Settings saves Store Profile / QR rules.
_listeners: list = []


def _wrap_listener(cb: Callable[[], None]):
    if getattr(cb, "__self__", None) is not None:
        return weakref.WeakMethod(cb)
    return weakref.ref(cb)


def _resolve_listener(ref):
    return ref() if isinstance(ref, weakref.ReferenceType) else ref


def subscribe_settings_change(cb: Callable[[], None]):
    for ref in list(_listeners):
        target = _resolve_listener(ref)
        if target is None:
            _listeners.remove(ref)
        elif target == cb:
            return
    try:
        _listeners.append(_wrap_listener(cb))
    except TypeError:
        _listeners.append(cb)


def unsubscribe_settings_change(cb: Callable[[], None]):
    for ref in list(_listeners):
        target = _resolve_listener(ref)
        if target is None or target == cb:
            _listeners.remove(ref)


def notify_settings_changed():
    dead = []
    for ref in list(_listeners):
        target = _resolve_listener(ref)
        if target is None:
            dead.append(ref)
            continue
        try:
            target()
        except RuntimeError:
            dead.append(ref)
        except Exception:
            pass
    for ref in dead:
        if ref in _listeners:
            _listeners.remove(ref)
