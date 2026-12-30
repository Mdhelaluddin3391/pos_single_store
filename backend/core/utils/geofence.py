import math
from django.core.cache import cache
from warehouse.models import Store

GEOFENCE_CACHE_KEY = 'geofence_active_stores_v1'
GEOFENCE_CACHE_TTL = 300

def haversine(lat1, lon1, lat2, lon2):
    """
    Computes Great-Circle distance between two points on Earth in kilometers.
    """
    try:
        lat1, lon1, lat2, lon2 = float(lat1), float(lon1), float(lat2), float(lon2)
    except (TypeError, ValueError):
        return float('inf')

    R = 6371.0  # Earth radius in km
    dLat = math.radians(lat2 - lat1)
    dLon = math.radians(lon2 - lon1)
    a = (math.sin(dLat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(dLon / 2) ** 2)
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


# Backward-compatibility alias
haversine_distance = haversine


def parse_polygon_points(polygon_coords):
    """
    Normalizes coordinates into a clean list of (lat, lng) float tuples.
    Supports:
      - [[lat, lng], [lat, lng], ...]
      - [{'lat': 12.9, 'lng': 77.5}, ...]
      - GeoJSON format: [[lng, lat], ...] (if detected or specified)
    """
    if not polygon_coords or not isinstance(polygon_coords, (list, tuple)):
        return []

    pts = []
    for item in polygon_coords:
        if isinstance(item, dict):
            lat = item.get('lat') or item.get('latitude')
            lng = item.get('lng') or item.get('lon') or item.get('longitude')
            if lat is not None and lng is not None:
                try:
                    pts.append((float(lat), float(lng)))
                except (ValueError, TypeError):
                    pass
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                # Standard leaflet order: [lat, lng]
                lat = float(item[0])
                lng = float(item[1])
                pts.append((lat, lng))
            except (ValueError, TypeError):
                pass

    return pts


def is_point_in_polygon(lat, lng, polygon_coords):
    """
    Determines if point (lat, lng) is inside a polygon using the Ray-Casting algorithm.
    Includes quick bounding-box pre-filtering for O(1) negative rejects.
    """
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError):
        return False

    pts = parse_polygon_points(polygon_coords)
    if len(pts) < 3:
        return False

    # Bounding-box pre-check before point-in-polygon ray casting
    lats = [p[0] for p in pts]
    lngs = [p[1] for p in pts]
    min_lat, max_lat = min(lats), max(lats)
    min_lng, max_lng = min(lngs), max(lngs)

    # Add small epsilon margin to bounds (approx 10 meters)
    eps = 0.0001
    if lat < min_lat - eps or lat > max_lat + eps or lng < min_lng - eps or lng > max_lng + eps:
        return False

    # 2. Ray-Casting Algorithm (Even-Odd rule)
    inside = False
    n = len(pts)
    p1_lat, p1_lng = pts[0]

    for i in range(1, n + 1):
        p2_lat, p2_lng = pts[i % n]

        # Check if horizontal ray at 'lat' crosses edge between p1 and p2
        if min(p1_lat, p2_lat) < lat <= max(p1_lat, p2_lat):
            if p1_lat != p2_lat:
                x_inters = (lat - p1_lat) * (p2_lng - p1_lng) / (p2_lat - p1_lat) + p1_lng
                if lng <= x_inters:
                    inside = not inside

        p1_lat, p1_lng = p2_lat, p2_lng

    return inside


def is_point_in_circle(lat, lng, circle_coords):
    """
    Checks if (lat, lng) is inside a circle definition:
    circle_coords can be:
      - {'center': [lat, lng], 'radius_km': 3.5}
      - {'center_lat': ..., 'center_lng': ..., 'radius_km': ...}
      - [center_lat, center_lng, radius_km]
    """
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError):
        return False

    if isinstance(circle_coords, dict):
        center = circle_coords.get('center')
        if center and isinstance(center, (list, tuple)) and len(center) >= 2:
            c_lat = float(center[0])
            c_lng = float(center[1])
        else:
            c_lat = float(circle_coords.get('center_lat') or circle_coords.get('lat', 0))
            c_lng = float(circle_coords.get('center_lng') or circle_coords.get('lng', 0))
        radius_km = float(circle_coords.get('radius_km', 5.0))
    elif isinstance(circle_coords, (list, tuple)) and len(circle_coords) >= 3:
        c_lat = float(circle_coords[0])
        c_lng = float(circle_coords[1])
        radius_km = float(circle_coords[2])
    else:
        return False

    dist = haversine(lat, lng, c_lat, c_lng)
    return dist <= radius_km


def is_point_in_zone(lat, lng, zone):
    """
    Checks if (lat, lng) falls inside a specific DeliveryZone instance.
    """
    if not zone or not getattr(zone, 'is_active', True):
        return False

    zone_type = getattr(zone, 'zone_type', 'POLYGON')
    coords = getattr(zone, 'coordinates', None)
    if not coords:
        return False

    if zone_type == 'CIRCLE':
        return is_point_in_circle(lat, lng, coords)
    else:
        return is_point_in_polygon(lat, lng, coords)


def find_store_and_zone_for_point(lat, lng):
    """
    Finds the servicing store and matched delivery zone for a given coordinate.
    
    Rules:
    1. Only active stores are considered.
    2. If a store has one or more ACTIVE delivery zones:
       - The point must fall inside at least one of those zones.
       - A store with custom zones will NEVER accept orders outside its zones.
    3. If a store has NO custom delivery zones defined (legacy mode):
       - Fallback to store.delivery_radius_km circle around the store center.
    4. If multiple stores cover the location, select the one with the smallest distance.
    
    Returns:
      (store, matched_zone, distance_km) or (None, None, None)
    """
    if lat is None or lng is None:
        return None, None, None

    try:
        lat = float(lat)
        lng = float(lng)
    except (ValueError, TypeError):
        return None, None, None

    stores = cache.get(GEOFENCE_CACHE_KEY)
    if stores is None:
        stores = list(
            Store.objects.filter(is_active=True, store_type='DARK_STORE')
            .prefetch_related('delivery_zones')
        )
        cache.set(GEOFENCE_CACHE_KEY, stores, timeout=GEOFENCE_CACHE_TTL)

    best_store = None
    best_zone = None
    min_distance = float('inf')

    for store in stores:
        if store.latitude is not None and store.longitude is not None:
            dist_to_store = haversine(lat, lng, store.latitude, store.longitude)
        else:
            dist_to_store = 1.0

        active_zones = [z for z in store.delivery_zones.all() if z.is_active]

        if active_zones:
            # Store has explicit geofence zones: STRICT MATCH ONLY
            for zone in active_zones:
                if is_point_in_zone(lat, lng, zone):
                    if dist_to_store < min_distance:
                        min_distance = dist_to_store
                        best_store = store
                        best_zone = zone
                    break # Found a matching zone for this store
        else:
            # Legacy fallback: store has no custom zones, use circular radius
            allowed_radius = float(store.delivery_radius_km) if store.delivery_radius_km is not None else 5.0
            if dist_to_store <= allowed_radius and dist_to_store < min_distance:
                min_distance = dist_to_store
                best_store = store
                best_zone = None

    if best_store:
        return best_store, best_zone, round(min_distance, 2)
    return None, None, None
