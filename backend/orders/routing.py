from django.urls import re_path
from . import consumers

websocket_urlpatterns = [
    re_path(r'ws/pos_scanner/$', consumers.POSScannerConsumer.as_asgi()),
    re_path(r'ws/orders/(?P<order_id>\d+)/$', consumers.OrderTrackingConsumer.as_asgi()),
    re_path(r'ws/store_orders/$', consumers.StoreOrdersConsumer.as_asgi()),
    re_path(r'ws/rider_tasks/$', consumers.RiderTasksConsumer.as_asgi()),
]
