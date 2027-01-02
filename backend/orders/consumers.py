import json
import urllib.parse
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError


@database_sync_to_async
def _authenticate_ws_user(scope):
    query_string = scope.get('query_string', b'').decode('utf-8')
    params = urllib.parse.parse_qs(query_string)
    token = params.get('token', [None])[0]
    if not token:
        return None
    try:
        from django.core.cache import cache
        from users.authentication import REVOKED_BEFORE_KEY_PREFIX
        access_token = AccessToken(token)
        user_id = access_token['user_id']
        revoked_before = cache.get(f'{REVOKED_BEFORE_KEY_PREFIX}{user_id}')
        if revoked_before is not None and int(access_token.get('iat') or 0) <= int(revoked_before):
            return None
        User = get_user_model()
        return User.objects.filter(id=user_id, is_active=True).first()
    except (InvalidToken, TokenError, Exception):
        return None


@database_sync_to_async
def _can_access_order(user, order_id):
    from .models import Order
    from core.utils.stores import user_can_access_store
    if getattr(user, 'is_superuser', False) or getattr(user, 'role', '') in ('ADMIN', 'CEO'):
        return True
    order = Order.objects.filter(id=order_id).only('user_id', 'store_id').first()
    if not order:
        return False
    if order.user_id == user.id:
        return True
    if getattr(user, 'role', '') in ('MANAGER', 'EMPLOYEE', 'CASHIER') and order.store_id:
        return user_can_access_store(user, order.store_id)
    return False


@database_sync_to_async
def _is_mega_store_id(store_id):
    from warehouse.models import Store
    return Store.objects.filter(id=store_id, store_type='MEGA_STORE').exists()


@database_sync_to_async
def _can_use_pos_scanner_store(store_id):
    from warehouse.models import Store
    store = Store.objects.filter(id=store_id, is_active=True).only('id', 'tenant_id', 'store_type').first()
    if not store or store.store_type == 'MEGA_STORE':
        return False
    if store.store_type == 'DARK_STORE' and Store.objects.filter(tenant_id=store.tenant_id, is_active=True, store_type='SUPER_STORE').exists():
        return False
    return True


@database_sync_to_async
def _resolve_ws_staff_store(user, requested_store_id):
    from core.utils.stores import parse_store_id, is_global_admin, get_user_allowed_store_ids
    req_sid = parse_store_id(requested_store_id)
    if is_global_admin(user):
        return req_sid or getattr(user, 'store_id', None)
    allowed = get_user_allowed_store_ids(user)
    if req_sid:
        return req_sid if req_sid in allowed else None
    if getattr(user, 'store_id', None):
        return user.store_id
    return sorted(allowed)[0] if allowed else None


@database_sync_to_async
def _get_rider_info(user):
    profile = getattr(user, 'rider_profile', None)
    store_ids = set()
    if getattr(user, 'store_id', None):
        store_ids.add(user.store_id)
    try:
        store_ids.update(user.registered_stores.values_list('id', flat=True))
    except Exception:
        pass
    return (profile.id if profile else None), list(store_ids)


class OrderTrackingConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.order_id = self.scope.get('url_route', {}).get('kwargs', {}).get('order_id')
        user = await _authenticate_ws_user(self.scope)
        if not user or not self.order_id:
            await self.close(code=4001)
            return
        if not await _can_access_order(user, self.order_id):
            await self.close(code=4003)
            return

        self.room_group_name = f"order_{self.order_id}"
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if hasattr(self, 'room_group_name'):
            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            data = json.loads(text_data)
            if data.get('type') == 'ping':
                await self.send(text_data=json.dumps({'type': 'pong'}))
        except Exception:
            pass

    async def order_event(self, event):
        await self.send(text_data=json.dumps({
            'type': event.get('event_type', 'ORDER_UPDATE'),
            'order_id': event.get('order_id'),
            'order_code': event.get('order_code'),
            'status': event.get('status'),
            'delivery_id': event.get('delivery_id'),
            'delivery_status': event.get('delivery_status'),
        }))


@database_sync_to_async
def _is_active_store_id(store_id):
    from warehouse.models import Store
    return Store.objects.filter(id=store_id, is_active=True).exists()


class StoreOrdersConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        user = await _authenticate_ws_user(self.scope)
        if not user or (getattr(user, 'role', '') not in ('ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR', 'EMPLOYEE', 'CASHIER') and not getattr(user, 'is_superuser', False)):
            await self.close(code=4001)
            return
        query_string = self.scope.get('query_string', b'').decode('utf-8')
        params = urllib.parse.parse_qs(query_string)
        requested_store_id = params.get('store_id', [None])[0]
        store_id = await _resolve_ws_staff_store(user, requested_store_id)
        if not store_id or not await _is_active_store_id(store_id):
            await self.close(code=4003)
            return
        self.room_group_name = f"store_orders_{store_id}"
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if hasattr(self, 'room_group_name'):
            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            data = json.loads(text_data)
            if data.get('type') == 'ping':
                await self.send(text_data=json.dumps({'type': 'pong'}))
        except Exception:
            pass

    async def order_event(self, event):
        await self.send(text_data=json.dumps({
            'type': event.get('event_type', 'ORDER_UPDATE'),
            'order_id': event.get('order_id'),
            'order_code': event.get('order_code'),
            'status': event.get('status'),
            'store_id': event.get('store_id'),
            'total_amount': event.get('total_amount'),
        }))


class RiderTasksConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        user = await _authenticate_ws_user(self.scope)
        if not user:
            await self.close(code=4001)
            return
        rider_id, store_ids = await _get_rider_info(user)
        if not rider_id:
            await self.close(code=4003)
            return

        self.groups_to_join = [f"rider_tasks_{rider_id}"] + [f"rider_store_tasks_{sid}" for sid in store_ids]
        for g in self.groups_to_join:
            await self.channel_layer.group_add(g, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        for g in getattr(self, 'groups_to_join', []):
            await self.channel_layer.group_discard(g, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            data = json.loads(text_data)
            if data.get('type') == 'ping':
                await self.send(text_data=json.dumps({'type': 'pong'}))
        except Exception:
            pass

    async def order_event(self, event):
        await self.send(text_data=json.dumps({
            'type': event.get('event_type', 'TASK_UPDATE'),
            'order_id': event.get('order_id'),
            'order_code': event.get('order_code'),
            'status': event.get('status'),
            'delivery_id': event.get('delivery_id'),
            'delivery_status': event.get('delivery_status'),
        }))


class POSScannerConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        user = await _authenticate_ws_user(self.scope)
        if not user:
            await self.close(code=4001)
            return
        if getattr(user, 'role', '') not in ('ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR', 'EMPLOYEE', 'CASHIER') and not getattr(user, 'is_superuser', False) and not getattr(user, 'is_staff', False):
            await self.close(code=4003)
            return

        query_string = self.scope.get('query_string', b'').decode('utf-8')
        params = urllib.parse.parse_qs(query_string)
        requested_store_id = params.get('store_id', [None])[0]
        store_id = await _resolve_ws_staff_store(user, requested_store_id)
        if not store_id or not await _can_use_pos_scanner_store(store_id):
            await self.close(code=4003)
            return

        self.store_id = store_id
        raw_counter = params.get('counter_name', params.get('counter', ['']))[0] or ''
        import re as _re
        c_slug = _re.sub(r'[^a-z0-9]+', '_', str(raw_counter).strip().lower()).strip('_')[:40]
        self.counter_slug = c_slug
        if c_slug:
            self.groups_to_join = [f'pos_scanner_group_{self.store_id}_{c_slug}']
        else:
            self.groups_to_join = [f'pos_scanner_group_{self.store_id}']

        for g in self.groups_to_join:
            await self.channel_layer.group_add(g, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        for g in getattr(self, 'groups_to_join', []):
            await self.channel_layer.group_discard(g, self.channel_name)

    # Handle incoming messages from WebSocket client (e.g. heartbeat ping)
    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            data = json.loads(text_data)
            if data.get('type') == 'ping':
                await self.send(text_data=json.dumps({'type': 'pong'}))
        except Exception:
            pass

    # Receive message from room group and forward to connected browser client
    async def pos_scan(self, event):
        payload = {
            'type': 'scan',
            'barcode': event.get('barcode'),
            'product': event.get('product'),
            'scan_id': event.get('scan_id'),
            'timestamp': event.get('timestamp'),
            'store_id': event.get('store_id'),
            'counter_name': event.get('counter_name') or '',
            'counter_slug': event.get('counter_slug') or '',
            'terminal_id': event.get('terminal_id') or '',
            'session_id': event.get('session_id') or '',
            'error': event.get('error')
        }
        await self.send(text_data=json.dumps(payload))

    # Real-time POS customer-facing display synchronization
    async def pos_display_update(self, event):
        payload = {
            'type': 'display_update',
            'data': event.get('data')
        }
        await self.send(text_data=json.dumps(payload))

