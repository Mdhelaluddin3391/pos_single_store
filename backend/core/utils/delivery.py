import datetime
from decimal import Decimal
from django.utils import timezone
from warehouse.models import Store

def get_store_operational_status(store):
    """
    Evaluates whether the given store is currently accepting online deliveries.
    Returns:
    {
        "is_closed": bool,
        "status_code": "AUTO" | "OPEN" | "PAUSED_RAIN" | "PAUSED_AUDIT" | "PAUSED_RIDERS" | "PAUSED_CUSTOM" | "NIGHT",
        "title": str,
        "subtitle": str,
        "badge": str,
        "icon": "moon" | "rain" | "audit" | "riders" | "alert" | "store",
        "opens_at": str or None,
    }
    """
    if not store:
        return {
            "is_closed": False,
            "status_code": "OPEN",
            "title": "",
            "subtitle": "",
            "badge": "",
            "icon": "store",
            "opens_at": None,
        }

    status = getattr(store, 'delivery_status', 'AUTO') or 'AUTO'

    if status == 'OPEN':
        return {
            "is_closed": False,
            "status_code": "OPEN",
            "title": "Store is Open",
            "subtitle": "Online deliveries are active.",
            "badge": "Open Now",
            "icon": "store",
            "opens_at": None,
        }

    if status == 'PAUSED_RAIN':
        return {
            "is_closed": True,
            "status_code": "PAUSED_RAIN",
            "title": "Deliveries Paused Due to Rain",
            "subtitle": "Riding conditions are currently unsafe due to heavy rainfall in your area. We'll resume deliveries as soon as weather conditions improve!",
            "badge": "Heavy Rain Alert",
            "icon": "rain",
            "opens_at": None,
        }

    if status == 'PAUSED_AUDIT':
        return {
            "is_closed": True,
            "status_code": "PAUSED_AUDIT",
            "title": "Store Under Restocking & Audit",
            "subtitle": "Our darkstore team is actively restocking shelves and performing inventory verification to bring you fresh stock. Back shortly!",
            "badge": "Restock & Audit Mode",
            "icon": "audit",
            "opens_at": None,
        }

    if status == 'PAUSED_RIDERS':
        return {
            "is_closed": True,
            "status_code": "PAUSED_RIDERS",
            "title": "High Demand – All Riders Busy",
            "subtitle": "All our delivery partners are currently busy fulfilling ongoing orders in your zone. We will reopen for new orders very shortly!",
            "badge": "High Demand",
            "icon": "riders",
            "opens_at": None,
        }

    if status == 'PAUSED_CUSTOM':
        custom_msg = getattr(store, 'custom_closed_reason', '') or ''
        return {
            "is_closed": True,
            "status_code": "PAUSED_CUSTOM",
            "title": "Store is Currently Closed",
            "subtitle": custom_msg.strip() if custom_msg.strip() else "Deliveries are temporarily unavailable. Please check back shortly!",
            "badge": "Store Notice",
            "icon": "alert",
            "opens_at": None,
        }

    # Default: AUTO (follows opening_time and closing_time)
    opening_time = getattr(store, 'opening_time', None)
    closing_time = getattr(store, 'closing_time', None)

    if not opening_time:
        opening_time = datetime.time(6, 0)
    if not closing_time:
        closing_time = datetime.time(22, 0)

    try:
        import zoneinfo
        now_local = timezone.now().astimezone(zoneinfo.ZoneInfo('Asia/Kolkata'))
    except Exception:
        now_local = timezone.localtime(timezone.now())
    current_time = now_local.time()

    opens_at_str = opening_time.strftime("%I:%M %p").lstrip("0")
    closes_at_str = closing_time.strftime("%I:%M %p").lstrip("0")

    is_open = True
    if opening_time < closing_time:
        # Standard daytime schedule e.g. 06:00 to 22:00
        is_open = (opening_time <= current_time < closing_time)
    else:
        # Overnight schedule e.g. 20:00 to 04:00
        is_open = (current_time >= opening_time or current_time < closing_time)

    if not is_open:
        return {
            "is_closed": True,
            "status_code": "NIGHT",
            "title": "We're Resting Right Now!",
            "subtitle": f"Online deliveries are paused for the night. We'll be back at {opens_at_str} with fresh stock and superfast delivery!",
            "badge": f"Opens at {opens_at_str}",
            "icon": "moon",
            "opens_at": opens_at_str,
        }

    return {
        "is_closed": False,
        "status_code": "AUTO",
        "title": "Store is Open",
        "subtitle": f"Operating hours: {opens_at_str} – {closes_at_str}",
        "badge": "Open Now",
        "icon": "store",
        "opens_at": None,
    }

def calculate_delivery_info(lat, lng, total_amount=0):
    if not lat or not lng:
        return {
            "delivery_fee": Decimal("25.00"),
            "base_delivery_fee": Decimal("25.00"),
            "surge_fee": Decimal("0.00"),
            "delivery_time_minutes": 15,
            "delivery_time_estimate": "10-15 MINS",
            "closest_store": None,
            "is_store_closed": False,
            "closure_info": None,
            "zone_id": None,
            "zone_name": None
        }

    # 1. Find servicing store and matched zone using geofencing
    from .geofence import find_store_and_zone_for_point
    closest_store, matched_zone, min_distance = find_store_and_zone_for_point(lat, lng)

    if closest_store:
        op_status = get_store_operational_status(closest_store)
        if op_status["is_closed"]:
            return {
                "delivery_fee": Decimal("0.00"),
                "base_delivery_fee": Decimal("0.00"),
                "surge_fee": Decimal("0.00"),
                "delivery_time_minutes": 0,
                "delivery_time_estimate": "Store Closed",
                "closest_store": closest_store,
                "free_delivery_threshold": Decimal("0.00"),
                "distance_km": round(min_distance, 2) if min_distance is not None else None,
                "is_store_closed": True,
                "closure_info": op_status,
                "zone_id": matched_zone.id if matched_zone else None,
                "zone_name": matched_zone.name if matched_zone else None
            }

    if not closest_store:
        # Check if the primary online Dark Store is closed so the closed message takes priority over distance check
        primary_store = Store.objects.filter(is_active=True, store_type='DARK_STORE').first()
        if primary_store:
            primary_status = get_store_operational_status(primary_store)
            if primary_status["is_closed"]:
                return {
                    "delivery_fee": Decimal("0.00"),
                    "base_delivery_fee": Decimal("0.00"),
                    "surge_fee": Decimal("0.00"),
                    "delivery_time_minutes": 0,
                    "delivery_time_estimate": "Store Closed",
                    "closest_store": primary_store,
                    "out_of_range": True,
                    "free_delivery_threshold": Decimal("0.00"),
                    "distance_km": None,
                    "is_store_closed": True,
                    "closure_info": primary_status,
                    "zone_id": None,
                    "zone_name": None
                }

        return {
            "delivery_fee": Decimal("0.00"),
            "base_delivery_fee": Decimal("0.00"),
            "surge_fee": Decimal("0.00"),
            "delivery_time_minutes": 0,
            "delivery_time_estimate": "Unavailable",
            "closest_store": None,
            "free_delivery_threshold": Decimal("0.00"),
            "distance_km": None,
            "is_store_closed": False,
            "closure_info": None,
            "zone_id": None,
            "zone_name": None
        }

    distance_km = min_distance if min_distance is not None else 1.0
    
    # Calculate zone delivery fee with distance-based fallback
    if matched_zone and matched_zone.delivery_fee is not None:
        base_zone_fee = Decimal(str(matched_zone.delivery_fee))
    elif matched_zone:
        base_zone_fee = Decimal("15.00")
    else:
        # Fallback when store has no custom drawn zones (legacy circular radius)
        per_km = closest_store.delivery_fee_per_km if closest_store.delivery_fee_per_km is not None else Decimal("3.00")
        base_zone_fee = Decimal(str(distance_km)) * per_km
        base_zone_fee = Decimal(round(base_zone_fee))
    
    surge_fee = Decimal("0.00")
    if closest_store.is_surge_active and closest_store.surge_fee:
        surge_fee = closest_store.surge_fee
        
    # Free Delivery rule: Unlocks 100% free delivery if cart exceeds store threshold
    try:
        total_dec = Decimal(str(total_amount)) if total_amount is not None and str(total_amount).strip() != '' else Decimal("0.00")
    except Exception:
        total_dec = Decimal("0.00")

    if closest_store.free_delivery_threshold and total_dec >= closest_store.free_delivery_threshold:
        delivery_fee = Decimal("0.00")
        surge_fee = Decimal("0.00")
    else:
        delivery_fee = base_zone_fee + surge_fee

    # 3. Calculate Base Delivery Time
    if matched_zone and matched_zone.estimated_delivery_time:
        delivery_time_estimate = matched_zone.estimated_delivery_time
        base_minutes = 15
    else:
        if distance_km <= 1:
            base_minutes = 10
        elif distance_km <= 2:
            base_minutes = 15
        elif distance_km <= 3:
            base_minutes = 20
        elif distance_km <= 4:
            base_minutes = 25
        elif distance_km <= 5:
            base_minutes = 30
        else:
            base_minutes = 45

        # Apply Surges / Delays to Time
        current_hour = timezone.localtime(timezone.now()).hour
        is_late_night = current_hour >= 23 or current_hour < 6

        if closest_store.is_surge_active or is_late_night:
            base_minutes += 10
            
        lower_bound = max(5, base_minutes - 5)
        delivery_time_estimate = f"{lower_bound}-{base_minutes} MINS"

    return {
        "delivery_fee": delivery_fee,
        "base_delivery_fee": max(Decimal("0.00"), delivery_fee - surge_fee),
        "surge_fee": surge_fee,
        "delivery_time_minutes": base_minutes,
        "delivery_time_estimate": delivery_time_estimate,
        "closest_store": closest_store,
        "free_delivery_threshold": closest_store.free_delivery_threshold,
        "distance_km": round(distance_km, 2),
        "is_store_closed": False,
        "closure_info": op_status,
        "zone_id": matched_zone.id if matched_zone else None,
        "zone_name": matched_zone.name if matched_zone else None
    }

