from django.db.models import Q, Count
from core.utils.geofence import haversine as haversine_distance
from .models import Delivery, RiderProfile


def assign_rider_to_package(package):
    """
    Smart Zepto-grade dispatch:
    Ranks online riders registered to the order's store by:
      1. Fewest currently active deliveries (load balancing)
      2. Proximity (Haversine km) to the dark store (when GPS is available)
    Falls back cleanly to rider=None if no store rider is currently online.
    """
    order_store = package.order.store if package.order else None

    rider = None
    if order_store:
        candidates = list(
            RiderProfile.objects.filter(is_online=True)
            .filter(Q(user__store=order_store) | Q(user__registered_stores=order_store))
            .distinct()
            .annotate(
                active_load=Count(
                    'deliveries',
                    filter=Q(deliveries__status__in=['ASSIGNED', 'AT_STORE', 'OUT_FOR_DELIVERY']),
                )
            )
        )
        if candidates:
            store_lat = getattr(order_store, 'latitude', None)
            store_lng = getattr(order_store, 'longitude', None)

            def _score(r):
                dist_km = 9999.0
                if (
                    store_lat is not None and store_lng is not None
                    and r.current_latitude is not None and r.current_longitude is not None
                ):
                    try:
                        dist_km = float(haversine_distance(store_lat, store_lng, r.current_latitude, r.current_longitude))
                    except Exception:
                        dist_km = 9999.0
                return (r.active_load, dist_km, r.id)

            candidates.sort(key=_score)
            rider = candidates[0]

    # Always ensure a Delivery record exists for this package
    delivery, created = Delivery.objects.get_or_create(
        package=package,
        defaults={'rider': rider, 'status': 'ASSIGNED'}
    )

    # If delivery already existed, update rider if we found one and it's not already assigned
    if not created and rider and delivery.rider is None:
        delivery.rider = rider
        delivery.status = 'ASSIGNED'
        delivery.save()

    return rider
