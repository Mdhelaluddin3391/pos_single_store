import logging
import time
import uuid

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.core.cache import cache
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

try:
    import razorpay
except ImportError:
    razorpay = None

from core.permissions import IsCashierOrAbove

logger = logging.getLogger(__name__)


class POSRemoteScanView(APIView):
    # Enforce standard authentication to read the JWT token
    permission_classes = [IsCashierOrAbove]

    @staticmethod
    def _counter_slug(raw_counter):
        import re
        s = re.sub(r'[^a-z0-9]+', '_', str(raw_counter or '').strip().lower()).strip('_')
        return s[:40]

    def get(self, request):
        """Fetch recent remote scans strictly scoped per store & counter_name (zero cross-counter leaks)."""
        from core.utils.stores import resolve_authorized_store_id
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        c_slug = self._counter_slug(request.query_params.get('counter_name') or request.query_params.get('counter'))
        if c_slug:
            counter_scans = cache.get(f'pos_recent_scans_{sid}_{c_slug}', [])
            if not isinstance(counter_scans, list):
                counter_scans = []
            return Response({"scans": counter_scans[:15], "counter": c_slug})
        store_scans = cache.get(f'pos_recent_scans_{sid}', [])
        if not isinstance(store_scans, list):
            store_scans = []
        return Response({"scans": store_scans[:15]})

    def post(self, request):
        raw_barcode = request.data.get('barcode')
        explicit_store_id = request.data.get('store_id')
        raw_counter = request.data.get('counter_name') or request.data.get('counter') or ''
        device_id = str(request.data.get('device_id') or '').strip()
        light_mode = bool(request.data.get('light', False))

        if not raw_barcode:
            return Response({"error": "Missing barcode"}, status=status.HTTP_400_BAD_REQUEST)

        from core.utils.stores import resolve_authorized_store_id
        from warehouse.models import Store
        resolved_store_id, err = resolve_authorized_store_id(request, raw_store_id=explicit_store_id)
        if err:
            return err
        store_obj = Store.objects.filter(id=resolved_store_id).first()
        if store_obj and store_obj.store_type == 'MEGA_STORE':
            return Response({"error": "POS scanner is disabled on Mega Store Hubs."}, status=status.HTTP_403_FORBIDDEN)

        # Device Heartbeat, Revocation, Session Expiry & Strict Admin Counter Lock (1 Phone = 1 Counter)
        terminal_id = str(request.data.get('terminal_id') or '').strip().upper()[:24]
        session_id = str(request.data.get('session_id') or '').strip()[:40]
        cashier_id = request.user.id if getattr(request.user, 'is_authenticated', False) else None
        cashier_name = ''
        if device_id:
            if cache.get(f'revoked_pair_device:{device_id}'):
                return Response(
                    {"error": "POS session closed or unpaired. Scan the Pairing QR on your POS PC.", "revoked": True, "session_expired": True},
                    status=status.HTTP_403_FORBIDDEN,
                )
            dev_key = f'store_paired_devices:{resolved_store_id}'
            devs = cache.get(dev_key)
            if isinstance(devs, list):
                touched = False
                for d in devs:
                    if str(d.get('device_id')) == device_id:
                        d['last_seen_ts'] = time.time()
                        # Admin-assigned counter always wins over client parameter!
                        if d.get('counter_name'):
                            raw_counter = d['counter_name']
                        if d.get('terminal_id'):
                            terminal_id = d['terminal_id']
                        if d.get('session_id'):
                            session_id = d['session_id']
                        if d.get('cashier_id'):
                            cashier_id = d['cashier_id']
                        if d.get('cashier_name'):
                            cashier_name = d['cashier_name']
                        touched = True
                        break
                if touched:
                    cache.set(dev_key, devs, timeout=30 * 24 * 3600)

            # Verify bound POS terminal session is still active (fail closed when cleared/expired!)
            if terminal_id and session_id:
                active_sess = cache.get(f'store_term_session:{resolved_store_id}:{terminal_id}')
                if not active_sess or str(active_sess) != session_id:
                    return Response(
                        {"error": "POS session expired. Re-scan Pairing QR on the PC.", "revoked": True, "session_expired": True},
                        status=status.HTTP_403_FORBIDDEN,
                    )

        c_slug = self._counter_slug(raw_counter)

        from catalog.barcode_services import normalize_barcode, find_product_by_barcode, build_pos_product_payload
        barcode = normalize_barcode(raw_barcode)

        # Heartbeat ping — returns locked assigned_counter, terminal metadata & dynamic store counters
        if barcode == 'PING':
            from users.store_pairing_views import _store_counters
            counters_list = _store_counters(store_obj) if store_obj else ['Counter 1']
            return Response({
                "status": "ok",
                "counter": c_slug,
                "counter_name": str(raw_counter).strip()[:40],
                "assigned_counter": str(raw_counter).strip()[:40],
                "terminal_id": terminal_id,
                "session_id": session_id,
                "cashier_name": cashier_name,
                "counters": counters_list,
            })

        # Ultra-lightweight Barcode-Only Mode: PC POS resolves product from its O(1) RAM index!
        product_payload = None
        if not light_mode:
            if store_obj:
                from pos.services import find_pos_item_by_barcode, serialize_pos_item_for_billing
                pos_item = find_pos_item_by_barcode(store_obj, barcode)
                if pos_item:
                    product_payload = serialize_pos_item_for_billing(pos_item)
            if not product_payload:
                product = find_product_by_barcode(barcode)
                if product:
                    product_payload = build_pos_product_payload(product, store_obj, raw_barcode=barcode)

        scan_id = str(uuid.uuid4())
        scan_time = time.time()
        scan_event = {
            'type': 'pos_scan',
            'barcode': barcode,
            'product': product_payload,
            'scan_id': scan_id,
            'timestamp': scan_time,
            'store_id': resolved_store_id,
            'error': None if (light_mode or product_payload) else f"Barcode '{barcode}' not found in catalog"
        }

        # Push to store/counter-isolated Django Cache ring buffer for fallback polling
        try:
            entry = {
                'scan_id': scan_id,
                'barcode': barcode,
                'product': product_payload,
                'timestamp': scan_time,
                'store_id': resolved_store_id,
                'terminal_id': terminal_id,
                'session_id': session_id,
                'cashier_id': cashier_id,
                'cashier_name': cashier_name,
                'counter_name': str(raw_counter).strip()[:40],
                'counter_slug': c_slug,
                'device_id': device_id,
                'error': scan_event['error']
            }
            cache_key = f'pos_recent_scans_{resolved_store_id}_{c_slug}' if c_slug else f'pos_recent_scans_{resolved_store_id}'
            recent_scans = cache.get(cache_key, [])
            if not isinstance(recent_scans, list):
                recent_scans = []
            recent_scans.insert(0, entry)
            cache.set(cache_key, recent_scans[:15], timeout=3600)
        except Exception:
            pass

        channel_layer = get_channel_layer()
        if channel_layer:
            try:
                scan_event['counter_name'] = str(raw_counter).strip()[:40]
                scan_event['counter_slug'] = c_slug
                scan_event['terminal_id'] = terminal_id
                scan_event['session_id'] = session_id
                target_group = f'pos_scanner_group_{resolved_store_id}_{c_slug}' if c_slug else f'pos_scanner_group_{resolved_store_id}'
                async_to_sync(channel_layer.group_send)(target_group, scan_event)
                if c_slug:
                    # Also broadcast to store-wide listeners (consumers without a counter filter)
                    async_to_sync(channel_layer.group_send)(f'pos_scanner_group_{resolved_store_id}', scan_event)
            except Exception as ws_err:
                logger.warning(f"POS Remote Scan WebSocket broadcast skipped: {ws_err}")

        if light_mode:
            return Response({
                "status": "ok",
                "scan_id": scan_id,
                "barcode": barcode,
                "counter_name": str(raw_counter).strip()[:40],
                "assigned_counter": str(raw_counter).strip()[:40],
            })
        if product_payload:
            return Response({"status": "ok", "scan_id": scan_id, "product": product_payload})
        else:
            return Response({
                "status": "not_found",
                "error": f"Barcode '{barcode}' not found in catalog",
                "scan_id": scan_id,
                "barcode": barcode,
                "product": None
            }, status=status.HTTP_404_NOT_FOUND)


def generate_png_qr_base64(text):
    if not text:
        return ""
    try:
        import qrcode
        import io
        import base64
        qr = qrcode.QRCode(version=1, box_size=10, border=2)
        qr.add_data(str(text))
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        with io.BytesIO() as buf:
            img.save(buf, format="PNG")
            encoded = base64.b64encode(buf.getvalue()).decode()
        return "data:image/png;base64," + encoded
    except Exception as e:
        logger.error("QR base64 error: %s", e)
        return ""


def _counter_slug(counter_name):
    raw = str(counter_name or '').strip().lower()
    cleaned = ''.join(ch if ch.isalnum() else '_' for ch in raw).strip('_')
    return '_'.join(part for part in cleaned.split('_') if part)[:40]


def _display_cache_key(store_id, counter_name=''):
    slug = _counter_slug(counter_name)
    if slug:
        return f'pos_display_state_{store_id}_{slug}'
    return f'pos_display_state_{store_id}'


def get_default_store_qr_payload(store_id=1, counter_name=''):
    slug = _counter_slug(counter_name)
    cache_key = f'pos_default_qr_payload_{store_id}_{slug}' if slug else f'pos_default_qr_payload_{store_id}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    import urllib.parse
    from warehouse.models import Store
    try:
        store_obj = Store.objects.filter(id=store_id).first()
    except Exception:
        store_obj = None
    payee_vpa = (store_obj.upi_id.strip() if store_obj and store_obj.upi_id else '')
    payee_name = (store_obj.pos_display_name or store_obj.name) if store_obj else 'Store'
    encoded_name = urllib.parse.quote(payee_name)
    default_upi_url = f"upi://pay?pa={payee_vpa}&pn={encoded_name}&cu=INR"
    default_qr_base64 = generate_png_qr_base64(default_upi_url)
    payload = {
        'status': 'STANDBY',
        'store_id': int(store_id or 1),
        'counter_name': str(counter_name or '').strip(),
        'counter_slug': slug,
        'store_name': payee_name,
        'total_amount': 0.0,
        'qr_amount': 0.0,
        'cart_subtotal': 0.0,
        'applied_discount': 0.0,
        'total_mrp': 0.0,
        'savings': 0.0,
        'items_count': 0,
        'items': [],
        'payment_method': '',
        'upi_url': default_upi_url,
        'qr_base64': default_qr_base64,
        'payee_name': payee_name,
        'payee_vpa': payee_vpa,
        'updated_at': time.time()
    }
    cache.set(cache_key, payload, timeout=300)
    return payload


class POSDisplaySyncView(APIView):
    """
    Real-time synchronization endpoint for POS Customer-Facing QR Display.
    Supports counter_name scoping so multiple POS counters in one store never overwrite each other.
    """
    permission_classes = [IsCashierOrAbove]

    def _reject_if_mega_store(self, store_id):
        from warehouse.models import Store
        s = Store.objects.filter(id=store_id).first()
        if s and s.store_type == 'MEGA_STORE':
            return Response({"error": "POS counter QR display is disabled on Mega Store Hubs."}, status=status.HTTP_403_FORBIDDEN)
        if s and s.store_type == 'DARK_STORE' and Store.objects.filter(is_active=True, store_type__in=['SUPER_STORE', 'RETAIL_STORE']).exists():
            return Response({"error": "POS counter QR display is disabled on Online Dark Stores."}, status=status.HTTP_403_FORBIDDEN)
        return None

    def get(self, request):
        from core.utils.stores import resolve_authorized_store_id
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        mega_err = self._reject_if_mega_store(store_id)
        if mega_err:
            return mega_err

        counter_name = str(request.query_params.get('counter_name') or '').strip()
        cache_key = _display_cache_key(store_id, counter_name)
        state = cache.get(cache_key)
        now = time.time()

        # If no active counter-specific state, fall back to store-level key only when counter_name is blank
        if (not state or not isinstance(state, dict) or state.get('status') != 'ACTIVE' or (now - state.get('updated_at', 0) > 1800)):
            if not counter_name:
                state = cache.get(f'pos_display_state_{store_id}')
            if not state or not isinstance(state, dict) or state.get('status') != 'ACTIVE' or (now - state.get('updated_at', 0) > 1800):
                return Response(get_default_store_qr_payload(store_id, counter_name))

        return Response(state)

    def post(self, request):
        from core.utils.stores import resolve_authorized_store_id
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        mega_err = self._reject_if_mega_store(store_id)
        if mega_err:
            return mega_err

        req_status = str(request.data.get('status', 'IDLE')).upper()
        counter_name = str(request.data.get('counter_name') or '').strip()
        counter_slug = _counter_slug(counter_name)
        cache_key = _display_cache_key(store_id, counter_name)
        now = time.time()

        if req_status == 'ACTIVE':
            try:
                total_amount = float(request.data.get('total_amount', 0))
            except (ValueError, TypeError):
                total_amount = 0.0

            raw_qr_amt = request.data.get('qr_amount', None)
            if raw_qr_amt is None:
                raw_qr_amt = request.data.get('upi_amount', None)
            try:
                qr_amount = float(raw_qr_amt) if raw_qr_amt is not None else total_amount
            except (ValueError, TypeError):
                qr_amount = total_amount

            from warehouse.models import Store
            store_obj = Store.objects.filter(id=store_id).first()
            is_mgr_or_admin = (
                getattr(request.user, 'is_superuser', False)
                or getattr(request.user, 'role', '') in ['ADMIN', 'CEO', 'MANAGER']
            )
            default_vpa = (store_obj.upi_id.strip() if store_obj and store_obj.upi_id else '')
            requested_vpa = str(request.data.get('payee_vpa') or '').strip() if is_mgr_or_admin else ''
            payee_vpa = requested_vpa or default_vpa
            default_name = (store_obj.pos_display_name or store_obj.name) if store_obj else 'Store'
            payee_name = (str(request.data.get('payee_name') or '').strip() if is_mgr_or_admin else '') or default_name

            import urllib.parse
            encoded_name = urllib.parse.quote(payee_name)
            note = urllib.parse.quote(str(request.data.get('note') or f"Bill-{int(now) % 1000000}")[:40])
            if qr_amount > 0 and payee_vpa:
                upi_url = f"upi://pay?pa={payee_vpa}&pn={encoded_name}&am={qr_amount:.2f}&cu=INR&tn={note}"
            elif payee_vpa:
                upi_url = f"upi://pay?pa={payee_vpa}&pn={encoded_name}&cu=INR"
            else:
                upi_url = ""

            try:
                items_count = int(request.data.get('items_count', 0))
            except (ValueError, TypeError):
                items_count = 0

            try:
                cart_subtotal = float(request.data.get('cart_subtotal', total_amount) or total_amount)
            except (ValueError, TypeError):
                cart_subtotal = total_amount

            try:
                applied_discount = float(request.data.get('applied_discount', 0) or 0)
            except (ValueError, TypeError):
                applied_discount = 0.0

            try:
                total_mrp = float(request.data.get('total_mrp', total_amount) or total_amount)
            except (ValueError, TypeError):
                total_mrp = total_amount

            items = request.data.get('items', [])
            payment_method = str(request.data.get('payment_method', '') or '').upper()

            qr_base64 = generate_png_qr_base64(upi_url) if upi_url else ""

            payload = {
                'status': 'ACTIVE',
                'store_id': int(store_id),
                'counter_name': counter_name,
                'counter_slug': counter_slug,
                'store_name': payee_name,
                'total_amount': total_amount,
                'qr_amount': qr_amount,
                'cart_subtotal': cart_subtotal,
                'applied_discount': applied_discount,
                'total_mrp': total_mrp,
                'savings': max(0.0, round(total_mrp - total_amount, 2)),
                'items_count': items_count,
                'items': items,
                'payment_method': payment_method,
                'upi_url': upi_url,
                'qr_base64': qr_base64,
                'payee_name': payee_name,
                'payee_vpa': payee_vpa,
                'updated_at': now
            }
        else:
            # When cashier resets or completes bill, revert to default store standby QR
            payload = get_default_store_qr_payload(store_id, counter_name)

        cache.set(cache_key, payload, timeout=1800)
        # Keep store-level fallback updated only when no explicit counter is named
        if not counter_slug:
            cache.set(f'pos_display_state_{store_id}', payload, timeout=1800)

        # Broadcast via Channel Layer to WebSocket subscribers
        channel_layer = get_channel_layer()
        if channel_layer:
            event = {
                'type': 'pos_display_update',
                'data': payload
            }
            try:
                async_to_sync(channel_layer.group_send)(f'pos_scanner_group_{store_id}', event)
            except Exception as e:
                logger.error("POS Display WS broadcast error: %s", e)

        return Response({"status": "ok", "data": payload})
