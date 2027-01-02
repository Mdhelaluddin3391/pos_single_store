"""Zero-SMS Store App Pairing Auth: Desktop-Generated 6-Digit Single-Use OTP + Employee Email."""
import datetime
import re
import secrets
import time
import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView

from core.utils.stores import resolve_authorized_store_id


def next_1am_ist_utc() -> datetime.datetime:
    """Return the exact next 01:00:00 AM IST cutoff as a UTC-aware datetime."""
    ist_now = timezone.localtime(timezone.now())
    cutoff_ist = ist_now.replace(hour=1, minute=0, second=0, microsecond=0)
    if ist_now >= cutoff_ist:
        cutoff_ist = cutoff_ist + datetime.timedelta(days=1)
    return cutoff_ist.astimezone(datetime.timezone.utc)


def apply_store_app_1am_expiry(refresh: RefreshToken) -> tuple[str, datetime.datetime]:
    """Cap both Refresh and Access tokens of a Store App session to the next 1:00 AM IST."""
    exp_utc = next_1am_ist_utc()
    exp_ts = int(exp_utc.timestamp())
    refresh['client'] = 'store_app'
    refresh['store_app_exp'] = exp_ts
    refresh['exp'] = exp_ts
    access = refresh.access_token
    access['client'] = 'store_app'
    access['store_app_exp'] = exp_ts
    access['exp'] = min(int(access['exp']), exp_ts)
    return str(access), exp_utc


class StoreAwareTokenRefreshSerializer(TokenRefreshSerializer):
    """Preserve the 1:00 AM IST hard expiry ceiling when a Store App refreshes its access token."""

    def validate(self, attrs):
        refresh_in = self.token_class(attrs['refresh'])
        store_app_exp = refresh_in.get('store_app_exp')
        data = super().validate(attrs)
        if store_app_exp:
            exp_ts = int(store_app_exp)
            if int(time.time()) >= exp_ts:
                from rest_framework_simplejwt.exceptions import InvalidToken
                raise InvalidToken('Daily 1:00 AM security logout — please sign in again.')
            if data.get('access'):
                acc = AccessToken(data['access'])
                acc['client'] = 'store_app'
                acc['store_app_exp'] = exp_ts
                acc['exp'] = min(int(acc['exp']), exp_ts)
                data['access'] = str(acc)
            if data.get('refresh'):
                ref = RefreshToken(data['refresh'])
                ref['client'] = 'store_app'
                ref['store_app_exp'] = exp_ts
                ref['exp'] = min(int(ref['exp']), exp_ts)
                data['refresh'] = str(ref)
            data['session_expires_at'] = datetime.datetime.fromtimestamp(exp_ts, tz=datetime.timezone.utc).isoformat()
        return data


class StoreAwareTokenRefreshView(TokenRefreshView):
    serializer_class = StoreAwareTokenRefreshSerializer

ALLOWED_STORE_APP_ROLES = {
    'ADMIN',
    'CEO',
    'MANAGER',
    'STORE_SUPERVISOR',
    'INVENTORY_MANAGER',
    'CASHIER',
    'EMPLOYEE',
}
PAIR_MANAGER_ROLES = {'ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR'}


def _counter_slug(raw):
    s = re.sub(r'[^a-z0-9]+', '_', str(raw or '').strip().lower()).strip('_')
    return s[:40] or 'counter_1'


def _is_pair_manager(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    return bool(getattr(user, 'is_superuser', False) or str(getattr(user, 'role', '')).upper() in PAIR_MANAGER_ROLES)


def _store_counters(store) -> list[str]:
    """Return dynamic active store counter names from PosTerminal (fallback to terminal_config['counters'])."""
    if store is None:
        return ['Counter 1']
    try:
        from orders.views.terminals import ensure_default_terminal
        from orders.models import PosTerminal
        ensure_default_terminal(store)
        names = list(
            PosTerminal.objects.filter(store=store, is_active=True)
            .order_by('terminal_id', 'id')
            .values_list('name', flat=True)
        )
        if names:
            return names[:50]
    except Exception:
        pass
    tcfg = store.terminal_config if isinstance(getattr(store, 'terminal_config', None), dict) else {}
    raw = tcfg.get('counters')
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(raw, list):
        for entry in raw:
            clean = str(entry or '').strip()[:40]
            key = clean.lower()
            if clean and key not in seen:
                seen.add(key)
                out.append(clean)
    if not out:
        out = ['Counter 1']
    return out[:20]


def _store_features_payload(store) -> dict:
    tcfg = store.terminal_config if isinstance(getattr(store, 'terminal_config', None), dict) else {}
    return {
        'business_profile': getattr(store, 'business_profile', 'GENERAL_GROCERY') or 'GENERAL_GROCERY',
        'bin_tracking_enabled': bool(getattr(store, 'bin_tracking_enabled', False)),
        'pos_loyalty_enabled': bool(getattr(store, 'pos_loyalty_enabled', True)),
        'features': tcfg.get('features') if isinstance(tcfg.get('features'), dict) else {},
        'loose_items_enabled': bool(tcfg.get('loose_items_enabled', False)),
        'weight_barcode_prefix': str(tcfg.get('weight_barcode_prefix') or '20'),
        'counters': _store_counters(store),
    }


class StoreCountersView(APIView):
    """Get or update dynamic POS counters list stored in Store.terminal_config['counters']."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from warehouse.models import Store
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'store_id': store.id, 'counters': _store_counters(store)})

    def post(self, request):
        if not _is_pair_manager(request.user):
            return Response(
                {'error': 'Only Admin, Manager, or Supervisor can manage store counters.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        from warehouse.models import Store
        store_id, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err:
            return err
        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)

        raw_list = request.data.get('counters')
        if not isinstance(raw_list, list):
            return Response({'error': 'counters must be a list of counter names.'}, status=status.HTTP_400_BAD_REQUEST)
        cleaned: list[str] = []
        seen: set[str] = set()
        for entry in raw_list:
            name = str(entry or '').strip()[:40]
            if name and name.lower() not in seen:
                seen.add(name.lower())
                cleaned.append(name)
        if not cleaned:
            return Response({'error': 'Keep at least one POS counter.'}, status=status.HTTP_400_BAD_REQUEST)
        cleaned = cleaned[:20]

        tcfg = dict(store.terminal_config) if isinstance(store.terminal_config, dict) else {}
        tcfg['counters'] = cleaned
        store.terminal_config = tcfg
        store.save(update_fields=['terminal_config'])
        return Response({'store_id': store.id, 'counters': cleaned})


def _client_ip(request) -> str:
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if xff:
        return xff.split(',')[0].strip()
    return str(request.META.get('REMOTE_ADDR') or 'unknown')


class GenerateStorePairingOTPView(APIView):
    """Desktop POS generates a single-use 6-digit OTP + Pairing QR for the store's wireless mobile scanner."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        role = str(getattr(request.user, 'role', '') or '').upper()
        if not getattr(request.user, 'is_superuser', False) and role not in ALLOWED_STORE_APP_ROLES:
            return Response(
                {'error': 'Your account is not authorized to pair a mobile scanner.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        from warehouse.models import Store

        store_id, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err:
            return err
        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)

        counter_name = str(request.data.get('counter_name') or 'Counter 1').strip()[:50] or 'Counter 1'
        raw_tid = str(request.data.get('terminal_id') or '').strip().upper()[:24]
        try:
            from orders.models import PosTerminal
            from orders.views.terminals import ensure_default_terminal
            ensure_default_terminal(store)
            term = (
                PosTerminal.objects.filter(store=store, terminal_id__iexact=raw_tid).first()
                if raw_tid
                else None
            ) or PosTerminal.objects.filter(store=store, name__iexact=counter_name).first()
            terminal_id = term.terminal_id if term else (raw_tid or 'POS-001')
            if term:
                counter_name = term.name
        except Exception:
            terminal_id = raw_tid or 'POS-001'

        # Reuse or create active POS billing session_id for this (store, terminal_id)
        sess_key = f'store_term_session:{store.id}:{terminal_id}'
        session_id = str(request.data.get('session_id') or '').strip() or str(cache.get(sess_key) or '').strip()
        if not session_id:
            session_id = f"SES-{uuid.uuid4().hex[:10].upper()}"
        cache.set(sess_key, session_id, timeout=24 * 3600)

        try:
            ttl_minutes = int(request.data.get('ttl_minutes') or 10)
        except (TypeError, ValueError):
            ttl_minutes = 10
        ttl_minutes = max(1, min(60, ttl_minutes))
        ttl_seconds = ttl_minutes * 60

        # Ensure unique unused 6-digit OTP
        otp_code = None
        for _ in range(12):
            candidate = f"{secrets.randbelow(1000000):06d}"
            if cache.get(f'store_pair_otp:{candidate}') is None:
                otp_code = candidate
                break
        if not otp_code:
            otp_code = f"{secrets.randbelow(1000000):06d}"

        now_ts = time.time()
        expires_at = now_ts + ttl_seconds
        cashier_name = getattr(request.user, 'name', '') or getattr(request.user, 'phone', '') or getattr(request.user, 'email', '')
        payload = {
            'otp': otp_code,
            'store_id': store.id,
            'store_name': store.pos_display_name or store.name,
            'terminal_id': terminal_id,
            'session_id': session_id,
            'counter_name': counter_name,
            'counter_slug': _counter_slug(counter_name),
            'created_by_id': request.user.id,
            'created_by_name': cashier_name,
            'created_at': now_ts,
            'expires_at': expires_at,
            'attempts': 0,
        }
        cache.set(f'store_pair_otp:{otp_code}', payload, timeout=ttl_seconds)

        return Response({
            'otp': otp_code,
            'store_id': store.id,
            'store_name': payload['store_name'],
            'terminal_id': terminal_id,
            'session_id': session_id,
            'cashier_id': request.user.id,
            'cashier_name': cashier_name,
            'counter_name': counter_name,
            'counter_slug': payload['counter_slug'],
            'ttl_seconds': ttl_seconds,
            'expires_at': datetime.datetime.fromtimestamp(expires_at, tz=datetime.timezone.utc).isoformat(),
        })


class StoreAppPairLoginView(APIView):
    """Store App login via Employee Email + single-use 6-digit Desktop Pairing OTP."""
    permission_classes = [AllowAny]

    def post(self, request):
        ip = _client_ip(request)
        rate_key = f'store_pair_rl:{ip}'
        tries = int(cache.get(rate_key) or 0)
        if tries >= 20:
            return Response(
                {'error': 'Too many failed pairing attempts. Please wait a few minutes and try again.'},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        email = str(request.data.get('email') or '').strip().lower()
        otp_raw = re.sub(r'\D+', '', str(request.data.get('otp') or ''))
        device_name = str(request.data.get('device_name') or 'Store Mobile').strip()[:80]

        if not email or '@' not in email:
            return Response({'error': 'Enter a valid employee email address.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(otp_raw) != 6:
            return Response({'error': 'Enter the 6-digit pairing OTP shown on your store POS PC.'}, status=status.HTTP_400_BAD_REQUEST)

        otp_key = f'store_pair_otp:{otp_raw}'
        record = cache.get(otp_key)
        if not isinstance(record, dict):
            cache.set(rate_key, tries + 1, timeout=300)
            return Response(
                {'error': 'Invalid or expired pairing OTP. Generate a fresh code on your POS PC.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        attempts = int(record.get('attempts') or 0) + 1
        if attempts > 5:
            cache.delete(otp_key)
            return Response(
                {'error': 'This OTP has been invalidated after too many attempts. Generate a new code.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        from warehouse.models import Store
        User = get_user_model()
        store = Store.objects.filter(id=record.get('store_id')).first()
        if not store:
            cache.delete(otp_key)
            return Response({'error': 'Paired store no longer exists.'}, status=status.HTTP_404_NOT_FOUND)

        if store.tenant_id:
            from saas.entitlements import compute_subscription_timing, get_tenant_subscription
            sub = get_tenant_subscription(store.tenant_id, auto_create=False)
            if not sub or compute_subscription_timing(sub).get('is_locked'):
                return Response(
                    {
                        'error': 'Store subscription is expired or suspended. Renew on Desktop POS → Settings → Plan & Billing.',
                        'code': 'SUBSCRIPTION_LOCKED',
                    },
                    status=status.HTTP_402_PAYMENT_REQUIRED,
                )

        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if not user:
            record['attempts'] = attempts
            rem = max(30, int(float(record.get('expires_at') or time.time()) - time.time()))
            cache.set(otp_key, record, timeout=rem)
            cache.set(rate_key, tries + 1, timeout=300)
            return Response(
                {'error': 'No active employee account found with this email. Add them in Team & Roles on your POS PC.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        role = str(getattr(user, 'role', '') or '').upper()
        if not getattr(user, 'is_superuser', False) and role not in ALLOWED_STORE_APP_ROLES:
            return Response(
                {'error': f'Role "{role or "UNKNOWN"}" is not authorized to sign in to the Store App.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Ensure employee belongs to this store or tenant
        same_tenant = bool(getattr(user, 'tenant_id', None) and user.tenant_id == store.tenant_id)
        assigned_store = (
            getattr(user, 'store_id', None) == store.id
            or (hasattr(user, 'registered_stores') and user.registered_stores.filter(id=store.id).exists())
        )
        if not (getattr(user, 'is_superuser', False) or assigned_store or (role in ('ADMIN', 'CEO') and same_tenant)):
            return Response(
                {'error': f'This employee is not assigned to "{store.name}".'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Single-use OTP: consume immediately upon verified pairing
        cache.delete(otp_key)
        cache.delete(rate_key)

        counter_name = str(record.get('counter_name') or 'Counter 1').strip()
        counter_slug = _counter_slug(counter_name)
        device_id = str(uuid.uuid4())

        # Record paired device in Redis list (max 40 devices per store)
        dev_key = f'store_paired_devices:{store.id}'
        devices = cache.get(dev_key)
        if not isinstance(devices, list):
            devices = []
        dev_entry = {
            'device_id': device_id,
            'device_name': device_name,
            'user_id': user.id,
            'email': user.email,
            'name': getattr(user, 'name', '') or user.email,
            'role': role,
            'counter_name': counter_name,
            'counter_slug': counter_slug,
            'terminal_id': str(record.get('terminal_id') or '').strip().upper(),
            'session_id': str(record.get('session_id') or '').strip(),
            'cashier_id': user.id,
            'cashier_name': (user.name or user.email or '').strip(),
            'paired_at': timezone.now().isoformat(),
            'last_seen_ts': timezone.now().timestamp(),
        }
        devices = [d for d in devices if not (d.get('email') == user.email and d.get('device_name') == device_name)]
        devices.insert(0, dev_entry)
        cache.set(dev_key, devices[:40], timeout=30 * 24 * 3600)

        # Make sure user's active store matches paired store
        if getattr(user, 'store_id', None) != store.id:
            user.store = store
            user.save(update_fields=['store'])

        refresh = RefreshToken.for_user(user)
        refresh['role'] = user.role
        refresh['designation'] = getattr(user, 'designation', '') or ''
        refresh['paired_counter'] = counter_name
        refresh['device_id'] = device_id
        access_str, exp_utc = apply_store_app_1am_expiry(refresh)

        from .serializers import UserSerializer
        user_data = UserSerializer(user).data

        return Response({
            'message': 'Store App paired successfully.',
            'token': access_str,
            'access': access_str,
            'refresh': str(refresh),
            'session_expires_at': exp_utc.isoformat(),
            'device_id': device_id,
            'counter_name': counter_name,
            'counter_slug': counter_slug,
            'terminal_id': dev_entry['terminal_id'],
            'session_id': dev_entry['session_id'],
            'store': {
                'id': store.id,
                'name': store.pos_display_name or store.name,
                'short_code': store.short_code or '',
                'store_type': store.store_type,
                'upi_id': store.upi_id or '',
                **_store_features_payload(store),
            },
            'user': user_data,
        })


class PairedDevicesListView(APIView):
    """List paired Store App phones with live Online / Last Seen heartbeat (Admin / Manager / Supervisor)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _is_pair_manager(request.user):
            return Response({'error': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        devices = cache.get(f'store_paired_devices:{store_id}')
        if not isinstance(devices, list):
            devices = []
        now_ts = time.time()
        enriched = []
        for d in devices:
            ls = float(d.get('last_seen_ts') or 0)
            ago = int(max(0, now_ts - ls)) if ls > 0 else None
            enriched.append({
                **d,
                'last_seen_ago_sec': ago,
                'online': bool(ago is not None and ago <= 45),
            })
        return Response({'devices': enriched})


class PairDeviceAuthenticatedView(APIView):
    """Authenticated Store App (logged in via Phone + OTP) scans Pairing QR or enters 6-digit OTP to bind 1 Phone = 1 Counter."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        rate_key = f'store_pair_auth_rl:{user.id}'
        tries = int(cache.get(rate_key) or 0)
        if tries >= 10:
            return Response(
                {'error': 'Too many invalid pairing attempts. Please wait a few minutes and try again.'},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        otp_raw = re.sub(r'\D+', '', str(request.data.get('otp') or ''))
        device_name = str(request.data.get('device_name') or 'Store Mobile').strip()[:80]
        device_id = str(request.data.get('device_id') or '').strip() or str(uuid.uuid4())

        if len(otp_raw) != 6:
            return Response({'error': 'Enter or scan a valid 6-digit pairing OTP.'}, status=status.HTTP_400_BAD_REQUEST)

        otp_key = f'store_pair_otp:{otp_raw}'
        record = cache.get(otp_key)
        if not isinstance(record, dict):
            cache.set(rate_key, tries + 1, timeout=300)
            return Response({'error': 'Invalid or expired Pairing QR / OTP. Generate a new one on the POS PC.'}, status=status.HTTP_401_UNAUTHORIZED)

        from warehouse.models import Store
        store = Store.objects.filter(id=record.get('store_id')).first()
        if not store:
            cache.delete(otp_key)
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)

        role = str(getattr(user, 'role', '') or '').upper()
        if not getattr(user, 'is_superuser', False) and role not in ALLOWED_STORE_APP_ROLES:
            return Response({'error': 'Your role is not permitted on the Store App.'}, status=status.HTTP_403_FORBIDDEN)

        # Strict Multi-Tenant Isolation: employee MUST belong to this exact store or tenant!
        same_tenant = bool(getattr(user, 'tenant_id', None) and store.tenant_id and user.tenant_id == store.tenant_id)
        assigned_store = (
            getattr(user, 'store_id', None) == store.id
            or (hasattr(user, 'registered_stores') and user.registered_stores.filter(id=store.id).exists())
        )
        if not (getattr(user, 'is_superuser', False) or assigned_store or (role in ('ADMIN', 'CEO') and same_tenant)):
            cache.set(rate_key, tries + 1, timeout=300)
            return Response(
                {'error': 'This pairing QR belongs to a different store account.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Single-use OTP consume immediately
        cache.delete(otp_key)
        cache.delete(rate_key)
        cache.delete(f'revoked_pair_device:{device_id}')

        counter_name = str(record.get('counter_name') or 'Counter 1').strip()[:50]
        counter_slug = _counter_slug(counter_name)
        terminal_id = str(record.get('terminal_id') or 'POS-001').strip().upper()[:24]
        session_id = str(record.get('session_id') or '').strip()
        cashier_id = record.get('created_by_id')
        cashier_name = str(record.get('created_by_name') or '').strip()[:80]
        now_ts = time.time()

        dev_key = f'store_paired_devices:{store.id}'
        devices = cache.get(dev_key)
        if not isinstance(devices, list):
            devices = []
        # Strict 1 Phone = 1 Counter: remove any prior binding for this device_id or same (user, device_name)
        devices = [
            d for d in devices
            if str(d.get('device_id')) != device_id and not (d.get('user_id') == user.id and d.get('device_name') == device_name)
        ]
        dev_entry = {
            'device_id': device_id,
            'device_name': device_name,
            'user_id': user.id,
            'phone': getattr(user, 'phone', '') or '',
            'email': getattr(user, 'email', '') or '',
            'name': getattr(user, 'name', '') or getattr(user, 'phone', '') or 'Staff',
            'role': role,
            'terminal_id': terminal_id,
            'session_id': session_id,
            'cashier_id': cashier_id,
            'cashier_name': cashier_name,
            'counter_name': counter_name,
            'counter_slug': counter_slug,
            'paired_at': timezone.now().isoformat(),
            'last_seen_ts': now_ts,
        }
        devices.insert(0, dev_entry)
        cache.set(dev_key, devices[:40], timeout=30 * 24 * 3600)

        return Response({
            'status': 'paired',
            'device_id': device_id,
            'terminal_id': terminal_id,
            'session_id': session_id,
            'cashier_id': cashier_id,
            'cashier_name': cashier_name,
            'counter_name': counter_name,
            'counter_slug': counter_slug,
            'store': {
                'id': store.id,
                'name': store.pos_display_name or store.name,
                'short_code': store.short_code or '',
                'store_type': store.store_type,
                'upi_id': store.upi_id or '',
                **_store_features_payload(store),
            },
        })


class ReassignPairedDeviceView(APIView):
    """Admin/Manager 1-click Move paired phone to another Counter."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _is_pair_manager(request.user):
            return Response({'error': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        store_id, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err:
            return err
        device_id = str(request.data.get('device_id') or '').strip()
        new_counter = str(request.data.get('counter_name') or '').strip()[:50]
        if not device_id or not new_counter:
            return Response({'error': 'device_id and counter_name are required.'}, status=status.HTTP_400_BAD_REQUEST)
        dev_key = f'store_paired_devices:{store_id}'
        devices = cache.get(dev_key)
        if not isinstance(devices, list):
            devices = []
        updated = False
        new_slug = _counter_slug(new_counter)
        for d in devices:
            if str(d.get('device_id')) == device_id:
                d['counter_name'] = new_counter
                d['counter_slug'] = new_slug
                updated = True
                break
        if not updated:
            return Response({'error': 'Paired device not found.'}, status=status.HTTP_404_NOT_FOUND)
        cache.set(dev_key, devices, timeout=30 * 24 * 3600)
        return Response({'status': 'reassigned', 'device_id': device_id, 'counter_name': new_counter, 'counter_slug': new_slug})


class RevokePairedDeviceView(APIView):
    """Revoke a paired Store App device entry."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _is_pair_manager(request.user):
            return Response({'error': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        store_id, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err:
            return err
        device_id = str(request.data.get('device_id') or '').strip()
        if not device_id:
            return Response({'error': 'device_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        dev_key = f'store_paired_devices:{store_id}'
        devices = cache.get(dev_key)
        if not isinstance(devices, list):
            devices = []
        kept = [d for d in devices if str(d.get('device_id')) != device_id]
        cache.set(dev_key, kept, timeout=30 * 24 * 3600)
        cache.set(f'revoked_pair_device:{device_id}', True, timeout=30 * 24 * 3600)
        return Response({'status': 'revoked', 'device_id': device_id, 'remaining': len(kept)})


class CloseTerminalSessionView(APIView):
    """Expire the active POS terminal pairing session (called on Disconnect button or POS logout/close)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        role = str(getattr(request.user, 'role', '') or '').upper()
        if not (getattr(request.user, 'is_superuser', False) or role in ALLOWED_STORE_APP_ROLES or _is_pair_manager(request.user)):
            return Response({'error': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        store_id, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err:
            return err
        terminal_id = str(request.data.get('terminal_id') or '').strip().upper()[:24]
        counter_name = str(request.data.get('counter_name') or '').strip()[:50]
        if not terminal_id and counter_name:
            try:
                from orders.models import PosTerminal
                term = PosTerminal.objects.filter(store_id=store_id, name__iexact=counter_name).first()
                if term:
                    terminal_id = term.terminal_id
            except Exception:
                pass
        if not terminal_id:
            terminal_id = 'POS-001'

        cache.delete(f'store_term_session:{store_id}:{terminal_id}')
        dev_key = f'store_paired_devices:{store_id}'
        devices = cache.get(dev_key)
        removed = 0
        if isinstance(devices, list):
            kept = []
            for d in devices:
                same_term = str(d.get('terminal_id') or '').upper() == terminal_id
                same_ctr = bool(counter_name and str(d.get('counter_name') or '').strip().lower() == counter_name.lower())
                if same_term or same_ctr:
                    removed += 1
                    cache.set(f"revoked_pair_device:{d.get('device_id')}", True, timeout=24 * 3600)
                else:
                    kept.append(d)
            cache.set(dev_key, kept, timeout=30 * 24 * 3600)
        return Response({'status': 'session_closed', 'terminal_id': terminal_id, 'disconnected_devices': removed})
