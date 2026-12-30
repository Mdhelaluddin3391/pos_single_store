import json
import time
import logging
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from .models import Delivery

User = get_user_model()
logger = logging.getLogger(__name__)

class LiveTrackingConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.delivery_id = self.scope.get('url_route', {}).get('kwargs', {}).get('delivery_id')
        if not self.delivery_id:
            await self.close(code=4000)
            return
        self.room_group_name = f'delivery_{self.delivery_id}'
        self.user = None
        self._joined_group = False
        self.last_update_time = 0
        self.last_db_persist_time = 0

        # Authenticate via token in query string
        query_string = self.scope.get('query_string', b'').decode('utf-8')
        import urllib.parse
        params = urllib.parse.parse_qs(query_string)
        token = params.get('token', [None])[0]

        if not token:
            await self.close(code=4001) # Unauthorized
            return

        user = await self.get_user_from_token(token)
        if not user:
            await self.close(code=4001)
            return

        self.user = user
        self.can_push_location = False

        allowed, is_assigned_rider = await self.authorize_delivery_access(user, self.delivery_id)
        if not allowed:
            await self.close(code=4003)
            return
        self.can_push_location = is_assigned_rider
        
        await self.channel_layer.group_add(
            self.room_group_name,
            self.channel_name
        )
        self._joined_group = True
        await self.accept()

    async def disconnect(self, close_code):
        if getattr(self, '_joined_group', False) and hasattr(self, 'room_group_name'):
            await self.channel_layer.group_discard(
                self.room_group_name,
                self.channel_name
            )

    async def receive(self, text_data):
        # Only the assigned rider may push GPS coordinates
        if not getattr(self, 'can_push_location', False):
            return
        # Throttle updates (max 1 per second per connection)
        current_time = time.time()
        if current_time - self.last_update_time < 1.0:
            return
        self.last_update_time = current_time

        try:
            text_data_json = json.loads(text_data)
        except Exception as e:
            logger.warning(f"Invalid JSON received in LiveTrackingConsumer: {e}")
            return

        raw_lat = text_data_json.get('latitude')
        raw_lng = text_data_json.get('longitude')

        if raw_lat is None or raw_lng is None:
            return
        try:
            import math
            latitude = float(raw_lat)
            longitude = float(raw_lng)
            if not (math.isfinite(latitude) and math.isfinite(longitude)):
                return
        except (ValueError, TypeError):
            return

        # High-Performance Caching & Throttled DB Persistence:
        # 1. Update in-memory Redis cache immediately for real-time reads & zero DB contention
        # 2. Persist to PostgreSQL only once every 45s to avoid database locking under load
        await self.cache_rider_location(self.user.id, latitude, longitude)
        if (current_time - self.last_db_persist_time) >= 45.0:
            self.last_db_persist_time = current_time
            await self.update_rider_location(self.user, latitude, longitude)

        # Broadcast to room group (Customer App listening) instantly
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'location_update',
                'latitude': latitude,
                'longitude': longitude
            }
        )

    async def location_update(self, event):
        latitude = event['latitude']
        longitude = event['longitude']

        await self.send(text_data=json.dumps({
            'latitude': latitude,
            'longitude': longitude
        }))

    @database_sync_to_async
    def get_user_from_token(self, token):
        try:
            access_token = AccessToken(token)
            user_id = access_token['user_id']
            return User.objects.select_related('rider_profile').filter(id=user_id, is_active=True).first()
        except (InvalidToken, TokenError, Exception):
            return None

    @database_sync_to_async
    def authorize_delivery_access(self, user, delivery_id):
        from core.utils.stores import user_can_access_store
        if not str(delivery_id).isdigit():
            return False, False
        delivery = Delivery.objects.select_related('rider', 'package__order').filter(id=int(delivery_id)).first()
        if not delivery:
            return False, False
        is_assigned_rider = bool(delivery.rider and delivery.rider.user_id == user.id)
        if is_assigned_rider:
            return True, True
        if getattr(user, 'is_superuser', False) or getattr(user, 'role', '') in ('ADMIN', 'CEO'):
            return True, False
        order = getattr(getattr(delivery, 'package', None), 'order', None)
        if order and order.user_id == user.id:
            return True, False
        if order and order.store_id and getattr(user, 'role', '') in ('MANAGER', 'EMPLOYEE', 'CASHIER'):
            return user_can_access_store(user, order.store_id), False
        return False, False

    @database_sync_to_async
    def cache_rider_location(self, user_id, lat, lng):
        try:
            from django.core.cache import cache
            cache.set(f"rider_loc_{user_id}", {'lat': lat, 'lng': lng}, timeout=300)
        except Exception:
            pass

    @database_sync_to_async
    def is_rider(self, user):
        return hasattr(user, 'rider_profile')

    @database_sync_to_async
    def update_rider_location(self, user, lat, lng):
        try:
            profile = user.rider_profile
            profile.current_latitude = lat
            profile.current_longitude = lng
            profile.save(update_fields=['current_latitude', 'current_longitude', 'last_updated'])
        except Exception as e:
            logger.error("Error updating rider location: %s", e)
