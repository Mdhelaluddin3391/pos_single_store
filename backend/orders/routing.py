from django.urls import re_path
from . import consumers

# Single-Store POS WebSockets only (live barcode scanner, display sync & store order updates)
websocket_urlpatterns = [
    re_path(r'ws/pos_scanner/$', consumers.POSScannerConsumer.as_asgi()),
    re_path(r'ws/store_orders/$', consumers.StoreOrdersConsumer.as_asgi()),
]
