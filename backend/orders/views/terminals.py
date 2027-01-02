"""Multi-Counter / Multi-Terminal POS Management & Counter-wise Reports."""
import datetime
import re
import secrets
import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from core.permissions import IsStaffOrAdmin
from core.utils.security import get_trusted_client_ip
from core.utils.stores import resolve_authorized_store_id
from orders.models import Order, POSShift, PosTerminal

ADMIN_MANAGER_ROLES = {'ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR'}
PC_ACT_CODE_PREFIX = 'pc_activation_code:'
PC_ACT_FAIL_PREFIX = 'pc_activation_fail:'
PC_ACT_TTL_SECONDS = 600  # 10 minutes single-use code


def _is_manager(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    return bool(getattr(user, 'is_superuser', False) or str(getattr(user, 'role', '')).upper() in ADMIN_MANAGER_ROLES)


def _next_terminal_codes(store) -> tuple[str, str]:
    """Generate next sequential POS-001 / C01 style codes for a store."""
    existing = set(PosTerminal.objects.filter(store=store).values_list('terminal_id', flat=True))
    n = 1
    while n <= 200:
        tid = f"POS-{n:03d}"
        if tid not in existing:
            return tid, f"C{n:02d}"
        n += 1
    return f"POS-{int(time.time()) % 10000:04d}", f"C{int(time.time()) % 100:02d}"


def ensure_default_terminal(store) -> PosTerminal | None:
    """Guarantee every store starts with strictly 1 default counter (POS-001 / Counter 1)."""
    if not store:
        return None
    first = PosTerminal.objects.filter(store=store).order_by('terminal_id', 'id').first()
    if first:
        return first
    tcfg = store.terminal_config if isinstance(getattr(store, 'terminal_config', None), dict) else {}
    raw_list = tcfg.get('counters')
    if isinstance(raw_list, list) and raw_list:
        created = []
        seen = set()
        for idx, nm in enumerate(raw_list[:20], start=1):
            clean = str(nm or '').strip()[:50]
            if not clean or clean.lower() in seen:
                continue
            seen.add(clean.lower())
            obj, _ = PosTerminal.objects.get_or_create(
                store=store,
                name=clean,
                defaults={
                    'terminal_id': f"POS-{idx:03d}",
                    'code': f"C{idx:02d}",
                    'register_label': f"Register {idx:02d}",
                    'is_active': True,
                },
            )
            created.append(obj)
        if created:
            return created[0]
    obj, _ = PosTerminal.objects.get_or_create(
        store=store,
        terminal_id='POS-001',
        defaults={
            'code': 'C01',
            'name': 'Counter 1',
            'register_label': 'Register 01',
            'is_active': True,
        },
    )
    return obj


def sync_store_counters_config(store) -> list[str]:
    """Mirror active PosTerminal names into Store.terminal_config['counters'] for seamless Store App sync."""
    ensure_default_terminal(store)
    names = list(
        PosTerminal.objects.filter(store=store, is_active=True)
        .order_by('terminal_id', 'id')
        .values_list('name', flat=True)
    )
    if not names:
        first = PosTerminal.objects.filter(store=store).order_by('terminal_id', 'id').first()
        if first:
            first.is_active = True
            first.save(update_fields=['is_active'])
            names = [first.name]
        else:
            names = ['Counter 1']
    tcfg = dict(store.terminal_config) if isinstance(store.terminal_config, dict) else {}
    if tcfg.get('counters') != names:
        tcfg['counters'] = names
        store.terminal_config = tcfg
        store.save(update_fields=['terminal_config'])
    return names


class PosTerminalSerializer(serializers.ModelSerializer):
    assigned_cashier_name = serializers.SerializerMethodField()
    assigned_cashier_role = serializers.SerializerMethodField()

    def get_assigned_cashier_name(self, obj):
        if obj.assigned_cashier_id and obj.assigned_cashier:
            return obj.assigned_cashier.name or obj.assigned_cashier.phone or obj.assigned_cashier.email or ''
        return ''

    def get_assigned_cashier_role(self, obj):
        if obj.assigned_cashier_id and obj.assigned_cashier:
            return getattr(obj.assigned_cashier, 'role', '') or ''
        return ''

    class Meta:
        model = PosTerminal
        fields = [
            'id',
            'store',
            'terminal_id',
            'code',
            'name',
            'register_label',
            'assigned_cashier',
            'assigned_cashier_name',
            'assigned_cashier_role',
            'lock_to_assigned_cashier',
            'invoice_prefix_override',
            'is_active',
            'device_fingerprint',
            'last_seen_at',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'store', 'last_seen_at', 'created_at', 'updated_at']


def _parse_date(raw: str | None, fallback: datetime.date) -> datetime.date:
    if not raw:
        return fallback
    try:
        return datetime.date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        return fallback


class PosTerminalViewSet(viewsets.ModelViewSet):
    """CRUD + Heartbeat + Counter-wise & Cashier-wise Reports for POS Terminals."""
    permission_classes = [IsStaffOrAdmin]
    serializer_class = PosTerminalSerializer

    def get_queryset(self):
        sid, err = resolve_authorized_store_id(self.request)
        if err or not sid:
            return PosTerminal.objects.none()
        from warehouse.models import Store
        store = Store.objects.filter(id=sid).first()
        if store:
            ensure_default_terminal(store)
        return (
            PosTerminal.objects.filter(store_id=sid)
            .select_related('assigned_cashier')
            .order_by('terminal_id', 'id')
        )

    def list(self, request, *args, **kwargs):
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        from warehouse.models import Store
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)
        ensure_default_terminal(store)

        terminals = list(
            PosTerminal.objects.filter(store=store)
            .select_related('assigned_cashier')
            .order_by('terminal_id', 'id')
        )
        today = timezone.localdate()
        now = timezone.now()

        # Bulk today's sales by counter_name (1 query!)
        sales_map = {}
        for row in (
            Order.objects.filter(store=store, order_type='OFFLINE', created_at__date=today)
            .exclude(status__in=['CANCELLED', 'FAILED'])
            .values('counter_name')
            .annotate(bills=Count('id'), sales=Sum('total_amount'))
        ):
            key = str(row.get('counter_name') or '').strip().lower()
            if key:
                sales_map[key] = {'bills': int(row['bills'] or 0), 'sales': float(row['sales'] or 0)}

        # Bulk open shifts by counter_name (1 query!)
        shift_map = {}
        for sh in (
            POSShift.objects.filter(store=store, status='OPEN')
            .select_related('cashier')
            .order_by('-opening_time')
        ):
            key = str(sh.counter_name or '').strip().lower()
            if key and key not in shift_map:
                shift_map[key] = {
                    'id': sh.id,
                    'cashier_name': (sh.cashier.name or sh.cashier.phone) if sh.cashier else '—',
                    'opening_float': float(sh.opening_float or 0),
                    'opening_time': sh.opening_time.isoformat() if sh.opening_time else None,
                }

        # Paired phones per counter from Redis
        paired_raw = cache.get(f'store_paired_devices:{store.id}')
        paired_map: dict[str, int] = {}
        online_phones_map: dict[str, int] = {}
        now_ts = time.time()
        if isinstance(paired_raw, list):
            for d in paired_raw:
                k = str(d.get('counter_name') or '').strip().lower()
                if not k:
                    continue
                paired_map[k] = paired_map.get(k, 0) + 1
                ls = float(d.get('last_seen_ts') or 0)
                if ls > 0 and (now_ts - ls) <= 45:
                    online_phones_map[k] = online_phones_map.get(k, 0) + 1

        out = []
        for t in terminals:
            data = PosTerminalSerializer(t).data
            key = t.name.strip().lower()
            ls_dt = t.last_seen_at
            ago = int(max(0, (now - ls_dt).total_seconds())) if ls_dt else None
            sm = sales_map.get(key, {'bills': 0, 'sales': 0.0})
            data.update({
                'online': bool(ago is not None and ago <= 90),
                'last_seen_ago_sec': ago,
                'today_bills': sm['bills'],
                'today_sales': sm['sales'],
                'active_shift': shift_map.get(key),
                'paired_phones': paired_map.get(key, 0),
                'online_phones': online_phones_map.get(key, 0),
            })
            out.append(data)

        return Response({'store_id': store.id, 'terminals': out})

    def create(self, request, *args, **kwargs):
        if not _is_manager(request.user):
            return Response({'error': 'Only Admin, Manager, or Supervisor can add POS counters.'}, status=status.HTTP_403_FORBIDDEN)
        sid, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err:
            return err
        from warehouse.models import Store
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)
        ensure_default_terminal(store)

        if PosTerminal.objects.filter(store=store).count() >= 100:
            return Response({'error': 'Maximum 100 terminals supported per store.'}, status=status.HTTP_400_BAD_REQUEST)

        from saas.entitlements import check_can_create_or_activate_counter
        ok_cnt, cnt_err = check_can_create_or_activate_counter(store.tenant_id, store.id)
        if not ok_cnt:
            return Response({'error': cnt_err, 'code': 'COUNTER_LIMIT_REACHED'}, status=status.HTTP_403_FORBIDDEN)

        auto_tid, auto_code = _next_terminal_codes(store)
        name = str(request.data.get('name') or '').strip()[:50]
        if not name:
            num = int(re.sub(r'\D+', '', auto_tid) or '1')
            name = f"Counter {num}"
        if PosTerminal.objects.filter(store=store, name__iexact=name).exists():
            return Response({'error': f'Counter "{name}" already exists.'}, status=status.HTTP_409_CONFLICT)

        tid = str(request.data.get('terminal_id') or auto_tid).strip().upper()[:24]
        if PosTerminal.objects.filter(store=store, terminal_id__iexact=tid).exists():
            tid = auto_tid
        code = str(request.data.get('code') or auto_code).strip().upper()[:12]
        reg = str(request.data.get('register_label') or f"Register {code.lstrip('C') or '01'}").strip()[:50]
        inv_pref = str(request.data.get('invoice_prefix_override') or '').strip().upper()[:24]
        lock_flag = bool(request.data.get('lock_to_assigned_cashier', False))

        cashier = None
        raw_cid = request.data.get('assigned_cashier')
        if raw_cid and str(raw_cid).isdigit():
            cashier = (
                get_user_model().objects.filter(
                    id=int(raw_cid), is_active=True, tenant_id=store.tenant_id
                )
                .filter(Q(store_id=store.id) | Q(registered_stores=store) | Q(role='ADMIN'))
                .first()
            )
            if not cashier:
                return Response({'error': 'Assigned cashier not found in this store.'}, status=status.HTTP_400_BAD_REQUEST)

        from warehouse.models import Store as _StoreModel
        from saas.entitlements import check_can_create_or_activate_counter
        with transaction.atomic():
            _StoreModel.objects.select_for_update().filter(id=store.id).first()
            ok_cnt, cnt_err = check_can_create_or_activate_counter(store.tenant_id, store.id)
            if not ok_cnt:
                return Response({'error': cnt_err, 'code': 'COUNTER_LIMIT_REACHED'}, status=status.HTTP_403_FORBIDDEN)
            term = PosTerminal.objects.create(
                store=store,
                terminal_id=tid,
                code=code,
                name=name,
                register_label=reg,
                assigned_cashier=cashier,
                lock_to_assigned_cashier=lock_flag,
                invoice_prefix_override=inv_pref,
                is_active=True,
            )
            sync_store_counters_config(store)

        return Response(PosTerminalSerializer(term).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if not _is_manager(request.user):
            return Response({'error': 'Only Admin, Manager, or Supervisor can modify POS counters.'}, status=status.HTTP_403_FORBIDDEN)
        term = self.get_object()
        store = term.store
        data = request.data

        if 'name' in data:
            new_name = str(data.get('name') or '').strip()[:50]
            if not new_name:
                return Response({'error': 'Counter name cannot be blank.'}, status=status.HTTP_400_BAD_REQUEST)
            if PosTerminal.objects.filter(store=store, name__iexact=new_name).exclude(pk=term.pk).exists():
                return Response({'error': f'Counter "{new_name}" already exists.'}, status=status.HTTP_409_CONFLICT)
            term.name = new_name

        if 'code' in data:
            term.code = str(data.get('code') or '').strip().upper()[:12]
        if 'register_label' in data:
            term.register_label = str(data.get('register_label') or '').strip()[:50]
        if 'invoice_prefix_override' in data:
            raw_pref = str(data.get('invoice_prefix_override') or '').strip().upper()[:12]
            if raw_pref and not re.match(r'^[A-Z0-9-]{2,12}$', raw_pref):
                return Response({'error': 'Invoice prefix override must be 2–12 alphanumeric/hyphen characters.'}, status=status.HTTP_400_BAD_REQUEST)
            term.invoice_prefix_override = raw_pref
        if 'lock_to_assigned_cashier' in data:
            term.lock_to_assigned_cashier = bool(data.get('lock_to_assigned_cashier'))
        if 'assigned_cashier' in data:
            raw_cid = data.get('assigned_cashier')
            if raw_cid in (None, '', 0, '0'):
                term.assigned_cashier = None
            elif str(raw_cid).isdigit():
                found_c = (
                    get_user_model().objects.filter(
                        id=int(raw_cid), is_active=True, tenant_id=store.tenant_id
                    )
                    .filter(Q(store_id=store.id) | Q(registered_stores=store) | Q(role='ADMIN'))
                    .first()
                )
                if not found_c:
                    return Response({'error': 'Assigned cashier not found in this store.'}, status=status.HTTP_400_BAD_REQUEST)
                term.assigned_cashier = found_c
        from warehouse.models import Store as _StoreModel
        with transaction.atomic():
            _StoreModel.objects.select_for_update().filter(id=store.id).first()
            if 'is_active' in data:
                next_active = bool(data.get('is_active'))
                if next_active and not term.is_active:
                    from saas.entitlements import check_can_create_or_activate_counter
                    ok_cnt, cnt_err = check_can_create_or_activate_counter(store.tenant_id, store.id, exclude_terminal_id=term.pk)
                    if not ok_cnt:
                        return Response({'error': cnt_err, 'code': 'COUNTER_LIMIT_REACHED'}, status=status.HTTP_403_FORBIDDEN)
                if not next_active and term.is_active:
                    active_others = PosTerminal.objects.filter(store=store, is_active=True).exclude(pk=term.pk).count()
                    if active_others < 1:
                        return Response({'error': 'At least one active POS counter is required.'}, status=status.HTTP_400_BAD_REQUEST)
                term.is_active = next_active

            term.save()
            sync_store_counters_config(store)
        return Response(PosTerminalSerializer(term).data)

    def destroy(self, request, *args, **kwargs):
        if not _is_manager(request.user):
            return Response({'error': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        term = self.get_object()
        store = term.store
        if PosTerminal.objects.filter(store=store).count() <= 1:
            return Response({'error': 'Cannot delete the only POS counter in the store.'}, status=status.HTTP_400_BAD_REQUEST)
        if term.is_active and PosTerminal.objects.filter(store=store, is_active=True).exclude(pk=term.pk).count() < 1:
            return Response({'error': 'Keep at least one active POS counter.'}, status=status.HTTP_400_BAD_REQUEST)
        term.delete()
        sync_store_counters_config(store)
        return Response({'status': 'deleted'})

    @action(detail=False, methods=['post'], url_path='heartbeat')
    def heartbeat(self, request):
        """Desktop PC POS heartbeat (~30s) updating live Online status & checking disable/lock rules."""
        sid, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err:
            return err
        from warehouse.models import Store
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)
        default_term = ensure_default_terminal(store)

        tid = str(request.data.get('terminal_id') or '').strip().upper()
        cname = str(request.data.get('counter_name') or '').strip()
        fp = str(request.data.get('device_fingerprint') or '').strip()[:120]

        term = None
        if tid:
            term = PosTerminal.objects.filter(store=store, terminal_id__iexact=tid).first()
        if not term and cname:
            term = PosTerminal.objects.filter(store=store, name__iexact=cname).first()
        if not term:
            term = default_term

        session_conflict = False
        conflict_msg = ''
        if term:
            now_dt = timezone.now()
            if fp and term.device_fingerprint and term.device_fingerprint != fp:
                # Never silently hijack a bound counter PC from another device
                session_conflict = True
                conflict_msg = (
                    f'Terminal {term.terminal_id} ({term.name}) is bound to another PC '
                    f'("{term.device_fingerprint}"). Ask a Manager to unbind it first.'
                )
            else:
                update_fields = []
                if not term.last_seen_at or (now_dt - term.last_seen_at).total_seconds() >= 90:
                    term.last_seen_at = now_dt
                    update_fields.append('last_seen_at')
                if fp and not term.device_fingerprint:
                    term.device_fingerprint = fp
                    update_fields.append('device_fingerprint')
                if update_fields:
                    term.save(update_fields=update_fields)

        locked_out = False
        lock_msg = ''
        if term and not term.is_active:
            locked_out = True
            lock_msg = f'Counter "{term.name}" ({term.terminal_id}) is disabled by Admin.'
        elif term and term.lock_to_assigned_cashier and term.assigned_cashier_id and not _is_manager(request.user):
            if request.user.id != term.assigned_cashier_id:
                locked_out = True
                who = term.assigned_cashier.name or term.assigned_cashier.phone or 'assigned cashier'
                lock_msg = f'Counter "{term.name}" is locked to {who}.'

        from saas.entitlements import issue_offline_lease
        offline_lease = issue_offline_lease(
            store.tenant_id,
            device_id=fp,
            terminal_id=term.terminal_id if term else '',
        )
        return Response({
            'status': 'ok',
            'terminal': PosTerminalSerializer(term).data if term else None,
            'counters': list(
                PosTerminal.objects.filter(store=store, is_active=True)
                .order_by('terminal_id', 'id')
                .values_list('name', flat=True)
            ),
            'locked_out': locked_out,
            'lock_message': lock_msg,
            'session_conflict': session_conflict,
            'conflict_message': conflict_msg,
            'offline_lease': offline_lease,
        })

    @action(detail=True, methods=['post'], url_path='unbind')
    def unbind_device(self, request, pk=None):
        """Unbind the registered PC from a counter seat so a replacement PC can claim it."""
        if not _is_manager(request.user):
            return Response({'error': 'Only Admin, Manager, or Supervisor can unbind a counter PC.'}, status=status.HTTP_403_FORBIDDEN)
        term = self.get_object()
        term.device_fingerprint = ''
        term.last_seen_at = None
        term.save(update_fields=['device_fingerprint', 'last_seen_at', 'updated_at'])
        return Response({'status': 'unbound', 'terminal': PosTerminalSerializer(term).data})

    @action(detail=False, methods=['post'], url_path='bind-device')
    def bind_device(self, request):
        """Bind a billing PC (device_fingerprint) to an existing or newly created counter (enforcing plan max_counters)."""
        sid, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err:
            return err
        from warehouse.models import Store
        from saas.entitlements import check_can_create_or_activate_counter, issue_offline_lease

        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)
        ensure_default_terminal(store)

        fp = str(request.data.get('device_fingerprint') or request.META.get('HTTP_X_EXIDASH_DEVICE') or '').strip()[:120]
        if not fp:
            return Response({'error': 'device_fingerprint is required to register a billing PC.'}, status=status.HTTP_400_BAD_REQUEST)

        req_tid = str(request.data.get('terminal_id') or '').strip().upper()[:24]
        req_name = str(request.data.get('name') or '').strip()[:50]
        force_rebind = bool(request.data.get('force', False)) and _is_manager(request.user)

        term = None
        if req_tid:
            term = PosTerminal.objects.filter(store=store, terminal_id__iexact=req_tid).first()
        elif req_name:
            term = PosTerminal.objects.filter(store=store, name__iexact=req_name).first()
        else:
            # Already bound to this device?
            term = PosTerminal.objects.filter(store=store, device_fingerprint=fp, is_active=True).first()
            if not term:
                # Claim an unbound active counter if available
                term = PosTerminal.objects.filter(store=store, is_active=True, device_fingerprint='').order_by('terminal_id', 'id').first()

        if term is None:
            # Create a new counter slot if allowed by plan (e.g., up to 5 counters)
            if not _is_manager(request.user):
                return Response(
                    {'error': 'No free counter slot available. Ask Store Admin/Manager to add a counter or unbind an old PC.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            ok_cnt, cnt_err = check_can_create_or_activate_counter(store.tenant_id, store.id)
            if not ok_cnt:
                return Response({'error': cnt_err, 'code': 'COUNTER_LIMIT_REACHED'}, status=status.HTTP_403_FORBIDDEN)
            auto_tid, auto_code = _next_terminal_codes(store)
            num = int(re.sub(r'\D+', '', auto_tid) or '1')
            new_name = req_name or f"Counter {num}"
            with transaction.atomic():
                term = PosTerminal.objects.create(
                    store=store,
                    terminal_id=auto_tid,
                    code=auto_code,
                    name=new_name,
                    register_label=f"Register {num:02d}",
                    device_fingerprint=fp,
                    last_seen_at=timezone.now(),
                    is_active=True,
                )
                sync_store_counters_config(store)
        else:
            if not term.is_active:
                return Response({'error': f'Counter "{term.name}" is disabled by Admin.'}, status=status.HTTP_403_FORBIDDEN)
            if term.device_fingerprint and term.device_fingerprint != fp and not force_rebind:
                return Response(
                    {
                        'error': f'Counter "{term.name}" ({term.terminal_id}) is already registered to another PC. Unbind it in Counters & Devices or pick another counter.',
                        'code': 'COUNTER_ALREADY_BOUND',
                    },
                    status=status.HTTP_409_CONFLICT,
                )
            term.device_fingerprint = fp
            term.last_seen_at = timezone.now()
            term.save(update_fields=['device_fingerprint', 'last_seen_at', 'updated_at'])

        # Release any older terminal previously bound to the exact same PC fingerprint in this store
        PosTerminal.objects.filter(store=store, device_fingerprint=fp).exclude(pk=term.pk).update(device_fingerprint='')

        offline_lease = issue_offline_lease(store.tenant_id, device_id=fp, terminal_id=term.terminal_id)
        return Response({
            'status': 'bound',
            'terminal': PosTerminalSerializer(term).data,
            'offline_lease': offline_lease,
        })

    @action(detail=False, methods=['post'], url_path='generate-activation-code')
    def generate_activation_code(self, request):
        """Generate a single-use 6-digit PC Activation Code (10-min TTL) for activating Counter 2..5 PCs without sharing Admin password."""
        if not _is_manager(request.user):
            return Response({'error': 'Only Store Admin, Manager, or Supervisor can generate PC activation codes.'}, status=status.HTTP_403_FORBIDDEN)
        sid, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err:
            return err
        from warehouse.models import Store
        from saas.entitlements import check_can_create_or_activate_counter
        from core.utils.audit import record_audit_log

        store = Store.objects.filter(id=sid, is_active=True).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)
        ensure_default_terminal(store)

        req_tid = str(request.data.get('terminal_id') or '').strip().upper()[:24]
        req_name = str(request.data.get('name') or '').strip()[:50]
        term = None
        if req_tid:
            term = PosTerminal.objects.filter(store=store, terminal_id__iexact=req_tid, is_active=True).first()
            if not term:
                return Response({'error': f'Counter "{req_tid}" not found or disabled.'}, status=status.HTTP_404_NOT_FOUND)
            if term.device_fingerprint and not bool(request.data.get('force_rebind', False)):
                return Response(
                    {'error': f'"{term.name}" is already bound to another PC. Unbind it first or pick a free counter slot.'},
                    status=status.HTTP_409_CONFLICT,
                )
        else:
            # Prefer an existing unbound active counter, else allocate a new counter seat up to plan max_counters
            term = PosTerminal.objects.filter(store=store, is_active=True, device_fingerprint='').order_by('terminal_id', 'id').first()
            if term is None:
                ok_cnt, cnt_err = check_can_create_or_activate_counter(store.tenant_id, store.id)
                if not ok_cnt:
                    return Response({'error': cnt_err, 'code': 'COUNTER_LIMIT_REACHED'}, status=status.HTTP_403_FORBIDDEN)
                auto_tid, auto_code = _next_terminal_codes(store)
                num = int(re.sub(r'\D+', '', auto_tid) or '1')
                new_name = req_name or f"Counter {num}"
                with transaction.atomic():
                    term = PosTerminal.objects.create(
                        store=store,
                        terminal_id=auto_tid,
                        code=auto_code,
                        name=new_name,
                        register_label=f"Register {num:02d}",
                        is_active=True,
                    )
                    sync_store_counters_config(store)

        # Generate collision-free 6-digit single-use activation code
        code = None
        for _ in range(10):
            cand = f"{secrets.randbelow(900000) + 100000:06d}"
            if not cache.get(f"{PC_ACT_CODE_PREFIX}{cand}"):
                code = cand
                break
        if not code:
            return Response({'error': 'Could not allocate activation code. Please retry.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        payload = {
            'store_id': store.id,
            'store_name': store.pos_display_name or store.name,
            'store_code': store.short_code or '',
            'tenant_id': store.tenant_id,
            'terminal_id': term.terminal_id,
            'terminal_pk': term.id,
            'terminal_name': term.name,
            'created_by_id': request.user.id,
        }
        cache.set(f"{PC_ACT_CODE_PREFIX}{code}", payload, timeout=PC_ACT_TTL_SECONDS)
        record_audit_log(
            action='PC_ACTIVATION_CODE_GENERATED',
            summary=f'Generated 1-time PC activation code for {term.name} ({term.terminal_id})',
            request=request,
            store=store,
            target_model='PosTerminal',
            target_id=str(term.id),
        )
        return Response({
            'code': code,
            'formatted_code': f"{code[:3]}-{code[3:]}",
            'terminal_id': term.terminal_id,
            'terminal_name': term.name,
            'store_name': payload['store_name'],
            'store_code': payload['store_code'],
            'expires_in_seconds': PC_ACT_TTL_SECONDS,
        })

    @action(detail=False, methods=['post'], url_path='activate-pc', permission_classes=[AllowAny])
    def activate_pc(self, request):
        """Redeem a single-use 6-digit PC Activation Code on a new workstation PC (no Admin password needed)."""
        ip = get_trusted_client_ip(request) or 'unknown'
        fail_key = f"{PC_ACT_FAIL_PREFIX}{ip}"
        fails = int(cache.get(fail_key) or 0)
        if fails >= 10:
            return Response(
                {'error': 'Too many invalid activation attempts. Please wait 15 minutes and try again.'},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        raw_code = re.sub(r'\D+', '', str(request.data.get('code') or ''))
        fp = str(request.data.get('device_fingerprint') or request.META.get('HTTP_X_EXIDASH_DEVICE') or '').strip()[:120]
        if len(raw_code) != 6:
            cache.set(fail_key, fails + 1, timeout=900)
            return Response({'error': 'Enter a valid 6-digit PC Activation Code.'}, status=status.HTTP_400_BAD_REQUEST)
        if not fp:
            return Response({'error': 'Device fingerprint is required to activate this PC.'}, status=status.HTTP_400_BAD_REQUEST)

        c_key = f"{PC_ACT_CODE_PREFIX}{raw_code}"
        meta = cache.get(c_key)
        if not isinstance(meta, dict):
            cache.set(fail_key, fails + 1, timeout=900)
            return Response(
                {'error': 'Activation code is invalid or expired. Ask your Store Admin for a fresh 6-digit code.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Single-use consumption
        cache.delete(c_key)
        cache.delete(fail_key)

        from warehouse.models import Store
        from core.utils.audit import record_audit_log

        store = Store.objects.filter(id=meta.get('store_id'), is_active=True).first()
        if not store:
            return Response({'error': 'Store is inactive or not found.'}, status=status.HTTP_404_NOT_FOUND)
        term = PosTerminal.objects.filter(store=store, terminal_id=meta.get('terminal_id'), is_active=True).first()
        if not term:
            return Response({'error': 'Target billing counter is no longer active.'}, status=status.HTTP_404_NOT_FOUND)

        with transaction.atomic():
            # Release any older terminal previously bound to this same PC fingerprint in this store
            PosTerminal.objects.filter(store=store, device_fingerprint=fp).exclude(pk=term.pk).update(device_fingerprint='')
            term.device_fingerprint = fp
            term.last_seen_at = timezone.now()
            term.save(update_fields=['device_fingerprint', 'last_seen_at', 'updated_at'])

        pc_name = str(request.data.get('pc_name') or '').strip()[:80]
        record_audit_log(
            action='PC_TERMINAL_ACTIVATED',
            summary=f'Activated workstation PC {pc_name or fp[:12]} as {term.name} ({term.terminal_id})',
            request=request,
            store=store,
            target_model='PosTerminal',
            target_id=str(term.id),
            changes={'device_fingerprint': fp[:24], 'pc_name': pc_name},
        )
        return Response({
            'activated': True,
            'store_id': store.id,
            'store_name': store.pos_display_name or store.name,
            'store_code': store.short_code or '',
            'terminal_id': term.terminal_id,
            'terminal_name': term.name,
            'message': f'This PC is now activated as {term.name} ({term.terminal_id}) for {store.pos_display_name or store.name}. Staff can now sign in.',
        })

    @action(detail=False, methods=['get'], url_path='report')
    def report(self, request):
        """Counter-wise & Cashier-wise performance report (Sales, Returns, Payment Split, Avg Bill)."""
        role = str(getattr(request.user, 'role', '') or '').upper()
        if not (getattr(request.user, 'is_superuser', False) or role in ('ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR', 'ACCOUNTANT')):
            return Response({'error': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        from warehouse.models import Store
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)
        ensure_default_terminal(store)

        today = timezone.localdate()
        start_date = _parse_date(request.query_params.get('start_date'), today - datetime.timedelta(days=6))
        end_date = _parse_date(request.query_params.get('end_date'), today)
        if end_date < start_date:
            start_date, end_date = end_date, start_date
        if (end_date - start_date).days > 366:
            start_date = end_date - datetime.timedelta(days=366)

        orders_qs = (
            Order.objects.filter(
                store=store,
                order_type='OFFLINE',
                created_at__date__gte=start_date,
                created_at__date__lte=end_date,
            )
            .exclude(status__in=['CANCELLED', 'FAILED'])
            .select_related('cashier')
            .prefetch_related('payments')
        )

        # Build lookup from terminal name -> metadata
        term_meta = {
            t.name.strip().lower(): {'terminal_id': t.terminal_id, 'code': t.code, 'is_active': t.is_active}
            for t in PosTerminal.objects.filter(store=store)
        }

        by_counter: dict[str, dict] = {}
        by_cashier: dict[str, dict] = {}

        def _blank(label: str) -> dict:
            return {
                'label': label,
                'bills': 0,
                'returns': 0,
                'return_refunds': Decimal('0.00'),
                'gross_sales': Decimal('0.00'),
                'discounts': Decimal('0.00'),
                'cash': Decimal('0.00'),
                'upi_card': Decimal('0.00'),
                'pay_later': Decimal('0.00'),
                'split': Decimal('0.00'),
                'other': Decimal('0.00'),
            }

        for o in orders_qs.iterator(chunk_size=500):
            cname = (o.counter_name or 'Counter 1').strip() or 'Counter 1'
            ck = cname.lower()
            cb = by_counter.setdefault(ck, {**_blank(cname), **(term_meta.get(ck) or {'terminal_id': '—', 'code': '', 'is_active': True})})

            cashier_lbl = (o.cashier.name or o.cashier.phone or o.cashier.email) if o.cashier_id and o.cashier else 'Unassigned'
            uk = str(o.cashier_id or 'none')
            ub = by_cashier.setdefault(uk, {**_blank(cashier_lbl), 'role': getattr(o.cashier, 'role', '') if o.cashier_id and o.cashier else ''})

            amt = Decimal(str(o.total_amount or '0.00'))
            disc = Decimal(str(o.discount_amount or '0.00'))
            pm = str(o.payment_method or '').upper()
            pay_rows = list(o.payments.all())

            for bucket in (cb, ub):
                bucket['bills'] += 1
                bucket['gross_sales'] += amt
                bucket['discounts'] += disc
                if pay_rows:
                    if len(pay_rows) > 1 or 'MIXED' in pm or 'SPLIT' in pm:
                        bucket['split'] += amt
                    for pr in pay_rows:
                        p_amt = Decimal(str(pr.amount or '0.00'))
                        p_m = str(pr.payment_method or '').upper()
                        if p_m in ('CASH', 'COD'):
                            bucket['cash'] += p_amt
                        elif 'UPI' in p_m or 'CARD' in p_m or 'ONLINE' in p_m or 'BANK' in p_m or 'RAZORPAY' in p_m:
                            bucket['upi_card'] += p_amt
                        elif p_m == 'PAY_LATER':
                            bucket['pay_later'] += p_amt
                        else:
                            bucket['other'] += p_amt
                else:
                    if pm in ('CASH', 'COD'):
                        bucket['cash'] += amt
                    elif 'UPI' in pm or 'CARD' in pm or 'ONLINE' in pm:
                        bucket['upi_card'] += amt
                    elif pm == 'PAY_LATER':
                        bucket['pay_later'] += amt
                    elif 'SPLIT' in pm or 'MIXED' in pm:
                        bucket['split'] += amt
                    else:
                        bucket['other'] += amt

        # Include actual CustomerReturnExchange rows (Order.status is DELIVERED on returns!)
        from orders.models import CustomerReturnExchange
        ret_qs = CustomerReturnExchange.objects.filter(
            order__store=store,
            order__order_type='OFFLINE',
            action='RETURN',
            created_at__date__gte=start_date,
            created_at__date__lte=end_date,
        ).select_related('order', 'order__cashier')
        for ret in ret_qs.iterator(chunk_size=500):
            o = ret.order
            cname = (o.counter_name or 'Counter 1').strip() or 'Counter 1'
            ck = cname.lower()
            cb = by_counter.setdefault(ck, {**_blank(cname), **(term_meta.get(ck) or {'terminal_id': '—', 'code': '', 'is_active': True})})
            cashier_lbl = (o.cashier.name or o.cashier.phone or o.cashier.email) if o.cashier_id and o.cashier else 'Unassigned'
            uk = str(o.cashier_id or 'none')
            ub = by_cashier.setdefault(uk, {**_blank(cashier_lbl), 'role': getattr(o.cashier, 'role', '') if o.cashier_id and o.cashier else ''})
            ref_amt = Decimal(str(ret.refund_amount or '0.00'))
            for bucket in (cb, ub):
                bucket['returns'] += 1
                bucket['return_refunds'] += ref_amt

        def _finalize(rows: list[dict]) -> list[dict]:
            out = []
            for r in rows:
                bills = r['bills']
                gross = float(r['gross_sales'].quantize(Decimal('0.01')))
                refunds = float(r['return_refunds'].quantize(Decimal('0.01')))
                net = round(max(0.0, gross - refunds), 2)
                out.append({
                    **r,
                    'gross_sales': gross,
                    'return_refunds': refunds,
                    'net_sales': net,
                    'discounts': float(r['discounts'].quantize(Decimal('0.01'))),
                    'cash': float(r['cash'].quantize(Decimal('0.01'))),
                    'upi_card': float(r['upi_card'].quantize(Decimal('0.01'))),
                    'pay_later': float(r['pay_later'].quantize(Decimal('0.01'))),
                    'split': float(r['split'].quantize(Decimal('0.01'))),
                    'other': float(r['other'].quantize(Decimal('0.01'))),
                    'avg_bill': round(net / bills, 2) if bills > 0 else 0.0,
                })
            return sorted(out, key=lambda x: (-x['net_sales'], x['label'].lower()))

        return Response({
            'store_id': store.id,
            'start_date': str(start_date),
            'end_date': str(end_date),
            'by_counter': _finalize(list(by_counter.values())),
            'by_cashier': _finalize(list(by_cashier.values())),
        })
