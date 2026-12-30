import logging
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)


def _safe_group_send(group_name, payload):
    try:
        channel_layer = get_channel_layer()
        if channel_layer:
            async_to_sync(channel_layer.group_send)(group_name, payload)
    except Exception as exc:
        logger.debug(f"WebSocket broadcast skipped for {group_name}: {exc}")


def broadcast_order_realtime(order, event_type='ORDER_UPDATE'):
    """
    Broadcasts real-time Zepto-grade order & fulfillment events to:
    1. Customer order tracking room (`order_<order.id>`)
    2. Store operations room (`store_orders_<store_id>`)
    3. Assigned rider room (`rider_tasks_<rider_id>`) if delivery exists
    Fail-safe: never interrupts DB transactions or REST responses.
    """
    if not order:
        return

    try:
        delivery = None
        rider_id = None
        delivery_id = None
        try:
            pkg = order.packages.select_related('delivery__rider').first()
            if pkg and hasattr(pkg, 'delivery') and pkg.delivery:
                delivery = pkg.delivery
                delivery_id = delivery.id
                rider_id = delivery.rider_id
        except Exception:
            pass

        payload = {
            'type': 'order_event',
            'event_type': event_type,
            'order_id': order.id,
            'order_code': order.order_id,
            'status': order.status,
            'store_id': order.store_id,
            'delivery_id': delivery_id,
            'delivery_status': delivery.status if delivery else None,
            'rider_id': rider_id,
            'total_amount': float(order.total_amount or 0),
        }

        _safe_group_send(f"order_{order.id}", payload)

        if order.store_id:
            _safe_group_send(f"store_orders_{order.store_id}", payload)

        if rider_id:
            _safe_group_send(f"rider_tasks_{rider_id}", payload)
        elif delivery_id and order.store_id:
            _safe_group_send(f"rider_store_tasks_{order.store_id}", payload)
    except Exception as exc:
        logger.debug(f"Realtime broadcast helper error: {exc}")
