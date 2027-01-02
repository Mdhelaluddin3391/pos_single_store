"""REST API views for Double-Entry Accounting, General Ledger, Manager Security PIN, Barcodes & Supplier Debit Notes."""
from decimal import Decimal
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.permissions import (
    IsAccountantOrAdmin,
    IsCashierOrAbove,
    IsFinanceOrInventoryOrManager,
    IsInventoryOrAdmin,
    IsPosCatalogAccess,
    IsSupervisorOrManagerOrAdmin,
)
from core.utils.audit import record_audit_log
from core.utils.stores import (
    get_user_allowed_store_ids,
    is_global_admin,
    resolve_authorized_store_id,
    resolve_user_tenant_id,
)
from warehouse.models import Store, Tenant
from .models import Account, JournalEntry, JournalLine, ProductBarcode, StaffSecurityPin, SupplierReturn
from .services import (
    compute_financial_statements,
    compute_trial_balance,
    ensure_default_coa,
    post_journal,
    sync_operations_to_ledger,
)

OVERRIDE_SIGNER_SALT = 'exidash-mgr-override-v1'
OVERRIDE_TTL_SECONDS = 120


def _resolve_scope(request):
    """
    Strictly resolve (tenant, store, error_response) using authorized store & tenant resolution.
    Never falls back to Tenant.objects.first() or unauthorized store_id.
    """
    store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
    if err is not None:
        return None, None, err
    store = Store.objects.select_related('tenant').filter(id=store_id).first() if store_id else None
    tenant = store.tenant if store and store.tenant_id else None
    if tenant is None:
        tid = resolve_user_tenant_id(request.user)
        if tid:
            tenant = Tenant.objects.filter(id=tid).first()
        elif is_global_admin(request.user):
            tenant = Tenant.objects.filter(slug='default').first() or Tenant.objects.first()
    if tenant is None:
        return None, None, Response({'error': 'Tenant workspace not resolved.'}, status=status.HTTP_403_FORBIDDEN)
    return tenant, store, None


def _check_month_unlocked_safe(store, date_val, action_label='modify accounting ledger'):
    if not store:
        return None
    try:
        from core.admin_views.accounting import _ensure_month_unlocked
        d = date_val
        if isinstance(d, str) and len(d) >= 7:
            period = d[:7]
        elif hasattr(d, 'strftime'):
            period = d.strftime('%Y-%m')
        else:
            period = timezone.localdate().strftime('%Y-%m')
        return _ensure_month_unlocked(store, period, action_label=action_label, channel='POS')
    except Exception:
        return None


def consume_manager_override_token(request, *, store_id=None, expected_action=None):
    """
    Verify & consume a single-use HMAC-signed manager override token minted by VerifyManagerPinView.
    Returns (payload_dict_or_None, error_str_or_None).
    """
    raw_tok = ''
    if isinstance(getattr(request, 'data', None), dict):
        raw_tok = str(request.data.get('override_token') or '').strip()
    if not raw_tok and hasattr(request, 'headers'):
        raw_tok = str(request.headers.get('X-Manager-Override-Token') or '').strip()
    if not raw_tok:
        return None, 'Manager override token required.'

    signer = TimestampSigner(salt=OVERRIDE_SIGNER_SALT)
    try:
        unsigned = signer.unsign(raw_tok, max_age=OVERRIDE_TTL_SECONDS)
    except SignatureExpired:
        return None, 'Manager override expired. Please re-enter Manager PIN.'
    except BadSignature:
        return None, 'Invalid manager override token.'

    parts = unsigned.split('|')
    if len(parts) < 5:
        return None, 'Malformed manager override token.'
    nonce, tok_tid, tok_sid, mgr_id, cashier_id = parts[:5]
    cache_key = f'mgr_override_nonce:{nonce}'
    cached = cache.get(cache_key)
    if not cached:
        return None, 'Manager override token already used or expired.'
    # Validate tenant, store, and cashier match
    if store_id is not None and tok_sid and str(tok_sid) != str(store_id):
        return None, 'Manager override token is not valid for this store.'
    if str(getattr(request.user, 'id', '')) != str(cashier_id):
        return None, 'Manager override token belongs to a different cashier session.'
    if expected_action and cached.get('action') and cached.get('action') not in ('ANY', expected_action):
        return None, f"Manager override token is not scoped for {expected_action}."
    cache.delete(cache_key)
    return cached, None


class AccountsListCreateView(APIView):
    permission_classes = [IsAccountantOrAdmin]

    def get(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        ensure_default_coa(tenant, store)
        rows = [
            {
                'id': a.id,
                'code': a.code,
                'name': a.name,
                'account_type': a.account_type,
                'opening_balance': float(a.opening_balance),
                'is_system': a.is_system,
                'is_active': a.is_active,
            }
            for a in Account.objects.filter(tenant=tenant, store=store).order_by('code')
        ]
        return Response({'accounts': rows})

    def post(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        code = str(request.data.get('code') or '').strip()[:20]
        name = str(request.data.get('name') or '').strip()[:120]
        atype = str(request.data.get('account_type') or 'EXPENSE').upper()
        if not (code and name) or atype not in dict(Account.ACCOUNT_TYPES):
            return Response({'error': 'Valid code, name, and account_type are required.'}, status=400)
        if Account.objects.filter(tenant=tenant, store=store, code=code).exists():
            return Response({'error': f'Account code {code} already exists.'}, status=400)
        try:
            ob = Decimal(str(request.data.get('opening_balance') or 0))
        except Exception:
            return Response({'error': 'Invalid opening_balance.'}, status=400)
        if ob != Decimal('0'):
            return Response(
                {'error': 'Set opening balances via a balanced Opening Journal Entry against 3000 Owner Capital to keep Trial Balance balanced.'},
                status=400,
            )
        acc = Account.objects.create(
            tenant=tenant,
            store=store,
            code=code,
            name=name,
            account_type=atype,
            opening_balance=Decimal('0.00'),
        )
        record_audit_log(
            action='COA_ACCOUNT_CREATE',
            summary=f'Created COA account {code} - {name} ({atype})',
            request=request,
            tenant=tenant,
            store=store,
            target_model='Account',
            target_id=str(acc.id),
        )
        return Response({'id': acc.id, 'code': acc.code, 'name': acc.name, 'account_type': acc.account_type}, status=201)


class AccountLedgerView(APIView):
    """Chronological Account General Ledger drilldown with running balance & date-range filter."""
    permission_classes = [IsAccountantOrAdmin]

    def get(self, request, code: str):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        ensure_default_coa(tenant, store)
        acc = Account.objects.filter(tenant=tenant, store=store, code=str(code).strip()).first()
        if not acc and str(code).isdigit():
            acc = Account.objects.filter(tenant=tenant, store=store, id=int(code)).first()
        if not acc:
            return Response({'error': 'Account not found.'}, status=404)

        from_date = (request.query_params.get('from_date') or request.query_params.get('start_date') or '').strip()
        to_date = (request.query_params.get('to_date') or request.query_params.get('end_date') or '').strip()

        base_qs = JournalLine.objects.filter(
            account=acc,
            entry__tenant=tenant,
            entry__is_posted=True,
        ).select_related('entry').order_by('entry__entry_date', 'entry__id', 'id')
        if store:
            base_qs = base_qs.filter(entry__store=store)

        opening = Decimal(str(acc.opening_balance or 0))
        is_debit_normal = acc.account_type in ('ASSET', 'EXPENSE')

        if from_date:
            prior = base_qs.filter(entry__entry_date__lt=from_date)
            for ln in prior.only('debit', 'credit'):
                delta = (ln.debit - ln.credit) if is_debit_normal else (ln.credit - ln.debit)
                opening += delta
            base_qs = base_qs.filter(entry__entry_date__gte=from_date)
        if to_date:
            base_qs = base_qs.filter(entry__entry_date__lte=to_date)

        running = opening
        entries = []
        tot_dr = Decimal('0.00')
        tot_cr = Decimal('0.00')
        for ln in base_qs[:500]:
            tot_dr += ln.debit
            tot_cr += ln.credit
            delta = (ln.debit - ln.credit) if is_debit_normal else (ln.credit - ln.debit)
            running += delta
            entries.append({
                'journal_id': ln.entry_id,
                'entry_number': ln.entry.entry_number,
                'entry_date': str(ln.entry.entry_date),
                'reference_type': ln.entry.reference_type,
                'reference_id': ln.entry.reference_id,
                'description': ln.entry.description,
                'narration': ln.narration,
                'debit': float(ln.debit),
                'credit': float(ln.credit),
                'running_balance': float(running.quantize(Decimal('0.01'))),
                'is_reversed': ln.entry.is_reversed,
            })

        return Response({
            'account': {
                'id': acc.id,
                'code': acc.code,
                'name': acc.name,
                'account_type': acc.account_type,
            },
            'opening_balance': float(opening.quantize(Decimal('0.01'))),
            'total_debit': float(tot_dr.quantize(Decimal('0.01'))),
            'total_credit': float(tot_cr.quantize(Decimal('0.01'))),
            'closing_balance': float(running.quantize(Decimal('0.01'))),
            'entries': entries,
        })


class JournalsListCreateView(APIView):
    permission_classes = [IsAccountantOrAdmin]

    def get(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        ensure_default_coa(tenant, store)
        qs = JournalEntry.objects.filter(tenant=tenant, store=store).prefetch_related('lines__account').order_by('-entry_date', '-id')
        ref_type = (request.query_params.get('reference_type') or '').strip().upper()
        if ref_type:
            qs = qs.filter(reference_type=ref_type)
        from_date = (request.query_params.get('from_date') or request.query_params.get('start_date') or '').strip()
        to_date = (request.query_params.get('to_date') or request.query_params.get('end_date') or '').strip()
        if from_date:
            qs = qs.filter(entry_date__gte=from_date)
        if to_date:
            qs = qs.filter(entry_date__lte=to_date)
        q = (request.query_params.get('q') or request.query_params.get('search') or '').strip()
        if q:
            qs = qs.filter(Q(entry_number__icontains=q) | Q(description__icontains=q) | Q(reference_id__icontains=q))

        try:
            page = max(1, int(request.query_params.get('page') or 1))
            page_size = max(10, min(500, int(request.query_params.get('page_size') or 150)))
        except (TypeError, ValueError):
            page, page_size = 1, 150

        total_count = qs.count()
        offset = (page - 1) * page_size
        data = []
        for j in qs[offset:offset + page_size]:
            lines = [
                {
                    'account_code': ln.account.code,
                    'account_name': ln.account.name,
                    'debit': float(ln.debit),
                    'credit': float(ln.credit),
                    'narration': ln.narration,
                }
                for ln in j.lines.all()
            ]
            data.append({
                'id': j.id,
                'entry_number': j.entry_number,
                'entry_date': str(j.entry_date),
                'reference_type': j.reference_type,
                'reference_id': j.reference_id,
                'description': j.description,
                'is_reversed': j.is_reversed,
                'total_debit': round(sum(x['debit'] for x in lines), 2),
                'total_credit': round(sum(x['credit'] for x in lines), 2),
                'lines': lines,
            })
        return Response({
            'journals': data,
            'count': total_count,
            'page': page,
            'page_size': page_size,
        })

    def post(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        ensure_default_coa(tenant, store)
        entry_date = request.data.get('entry_date') or timezone.localdate()
        lock_err = _check_month_unlocked_safe(store, entry_date, action_label='post manual journal entry')
        if lock_err is not None:
            return lock_err

        desc = str(request.data.get('description') or '').strip()
        raw_lines = request.data.get('lines') or []
        if not desc or not isinstance(raw_lines, list):
            return Response({'error': 'description and lines[] are required.'}, status=400)
        resolved_lines = []
        for ln in raw_lines:
            acc = None
            if ln.get('account_id'):
                # Enforce store=store to keep store-level Trial Balance balanced
                acc = Account.objects.filter(id=ln['account_id'], tenant=tenant, store=store).first()
            elif ln.get('account_code'):
                acc = Account.objects.filter(code=str(ln['account_code']), tenant=tenant, store=store).first()
            if not acc:
                return Response({'error': f"Account not found in this store: {ln}"}, status=400)
            resolved_lines.append({
                'account': acc,
                'debit': ln.get('debit') or 0,
                'credit': ln.get('credit') or 0,
                'narration': ln.get('narration') or '',
            })
        try:
            je = post_journal(
                tenant=tenant,
                store=store,
                entry_date=entry_date,
                reference_type='MANUAL',
                description=desc,
                lines=resolved_lines,
                created_by=request.user,
            )
            record_audit_log(
                action='JOURNAL_POST',
                summary=f'Posted manual journal {je.entry_number}: {desc}',
                request=request,
                tenant=tenant,
                store=store,
                target_model='JournalEntry',
                target_id=str(je.id),
            )
            return Response({'id': je.id, 'entry_number': je.entry_number}, status=201)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=400)


class JournalReverseView(APIView):
    permission_classes = [IsAccountantOrAdmin]

    def post(self, request, pk: int):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        with transaction.atomic():
            qs = JournalEntry.objects.select_for_update().filter(id=pk, tenant=tenant)
            if store is not None:
                qs = qs.filter(store=store)
            orig = qs.first()
            if not orig:
                return Response({'error': 'Journal entry not found.'}, status=404)
            if orig.reference_type == 'REVERSAL':
                return Response({'error': 'Cannot reverse an existing reversal journal entry.'}, status=400)
            if orig.is_reversed:
                return Response({'error': 'Journal entry is already reversed.'}, status=400)

            lock_err = _check_month_unlocked_safe(orig.store, orig.entry_date, action_label='reverse journal entry')
            if lock_err is not None:
                return lock_err
            lock_err_now = _check_month_unlocked_safe(orig.store, timezone.localdate(), action_label='post reversal journal')
            if lock_err_now is not None:
                return lock_err_now

            orig_lines = list(orig.lines.select_related('account').all())
            rev_lines = [
                {'account': ln.account, 'debit': ln.credit, 'credit': ln.debit, 'narration': f"Reversal of {orig.entry_number}"}
                for ln in orig_lines
            ]
            rev = post_journal(
                tenant=tenant,
                store=orig.store,
                entry_date=timezone.localdate(),
                reference_type='REVERSAL',
                reference_id=str(orig.id),
                description=f"Reversal: {orig.description}",
                lines=rev_lines,
                created_by=request.user,
            )
            orig.is_reversed = True
            orig.reversed_by = rev
            orig.save(update_fields=['is_reversed', 'reversed_by'])
            record_audit_log(
                action='JOURNAL_REVERSE',
                summary=f'Reversed journal {orig.entry_number} with {rev.entry_number}',
                request=request,
                tenant=tenant,
                store=orig.store,
                target_model='JournalEntry',
                target_id=str(orig.id),
                changes={'reversed_by': rev.entry_number},
            )
        return Response({'id': rev.id, 'entry_number': rev.entry_number}, status=201)


class SyncOperationsView(APIView):
    permission_classes = [IsAccountantOrAdmin]

    def post(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        res = sync_operations_to_ledger(tenant, store, user=request.user)
        return Response({'success': True, 'posted': res})


class TrialBalanceView(APIView):
    permission_classes = [IsAccountantOrAdmin]

    def get(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        from_date = (request.query_params.get('from_date') or request.query_params.get('start_date') or '').strip() or None
        to_date = (request.query_params.get('to_date') or request.query_params.get('end_date') or request.query_params.get('as_of_date') or '').strip() or None
        return Response(compute_trial_balance(tenant, store, from_date=from_date, to_date=to_date))


class SetSecurityPinView(APIView):
    permission_classes = [IsSupervisorOrManagerOrAdmin]

    def post(self, request):
        pin = str(request.data.get('pin') or '').strip()
        if not pin.isdigit() or not (4 <= len(pin) <= 6):
            return Response({'error': 'PIN must be 4 to 6 digits.'}, status=400)
        if len(set(pin)) == 1:
            return Response({'error': 'PIN cannot be all identical digits (e.g. 0000 or 1111).'}, status=400)

        tenant, store, err = _resolve_scope(request)
        if err:
            return err

        target_user = request.user
        target_uid = request.data.get('user_id')
        if target_uid and str(target_uid) != str(request.user.id):
            if getattr(request.user, 'role', '') not in ('ADMIN', 'CEO') and not request.user.is_superuser:
                return Response({'error': 'Only Admin/CEO can set PINs for other staff members.'}, status=403)
            U = get_user_model()
            qs = U.objects.filter(id=target_uid)
            if not is_global_admin(request.user):
                qs = qs.filter(tenant=tenant).exclude(is_superuser=True).exclude(role='CEO')
            found = qs.first()
            if not found:
                return Response({'error': 'Target staff member not found in your workspace.'}, status=404)
            target_user = found

        # Enforce PIN only on roles eligible to approve overrides
        if not target_user.is_superuser and str(getattr(target_user, 'role', '') or '').upper() not in ('ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR'):
            return Response(
                {'error': 'Manager Override PINs can only be set for Admin, Manager, or Store Supervisor roles.'},
                status=400,
            )

        obj, created = StaffSecurityPin.objects.update_or_create(
            user=target_user,
            defaults={'pin_hash': make_password(pin)},
        )
        record_audit_log(
            action='PIN_SET' if created else 'PIN_RESET',
            summary=f"{'Set' if created else 'Updated'} Manager Override PIN for {target_user.name or target_user.email}",
            request=request,
            tenant=tenant,
            store=store,
            target_model='StaffSecurityPin',
            target_id=str(target_user.id),
        )
        return Response({'success': True, 'user_id': target_user.id, 'updated_at': obj.updated_at})


class PinVerifyRateThrottle(ScopedRateThrottle):
    scope = 'auth'


class VerifyManagerPinView(APIView):
    permission_classes = [IsCashierOrAbove]
    throttle_classes = [PinVerifyRateThrottle]

    def post(self, request):
        pin = str(request.data.get('pin') or '').strip()
        reason = str(request.data.get('reason') or 'POS override').strip()[:200]
        action_scope = str(request.data.get('action') or 'ANY').strip().upper()[:40]
        if not pin.isdigit() or not (4 <= len(pin) <= 6):
            return Response({'valid': False, 'error': 'Invalid PIN format.'}, status=400)

        tenant, store, err = _resolve_scope(request)
        if err:
            return err

        lock_key = f"mgr_pin_fail:{tenant.id}:{store.id if store else 0}:{request.user.id}"
        fail_count = int(cache.get(lock_key) or 0)
        if fail_count >= 5:
            return Response(
                {'valid': False, 'error': 'Too many invalid Manager PIN attempts. Locked for 15 minutes.'},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        allowed_roles = ('ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR')
        pins = StaffSecurityPin.objects.select_related('user').filter(
            user__role__in=allowed_roles,
            user__is_active=True,
            user__tenant=tenant,
        )
        if store is not None:
            # Restrict approvals to managers assigned to THIS store or tenant-wide Admins
            pins = pins.filter(
                Q(user__role__in=('ADMIN', 'CEO'))
                | Q(user__is_superuser=True)
                | Q(user__store_id=store.id)
                | Q(user__registered_stores=store)
            ).distinct()

        for sp in pins:
            if check_password(pin, sp.pin_hash):
                cache.delete(lock_key)
                nonce = uuid.uuid4().hex[:16]
                signer = TimestampSigner(salt=OVERRIDE_SIGNER_SALT)
                tok_payload = f"{nonce}|{tenant.id}|{store.id if store else ''}|{sp.user.id}|{request.user.id}"
                override_token = signer.sign(tok_payload)
                cache.set(
                    f'mgr_override_nonce:{nonce}',
                    {
                        'manager_id': sp.user.id,
                        'manager_name': sp.user.name or sp.user.email,
                        'manager_role': sp.user.role,
                        'cashier_id': request.user.id,
                        'action': action_scope,
                        'reason': reason,
                    },
                    timeout=OVERRIDE_TTL_SECONDS,
                )
                record_audit_log(
                    action='OVERRIDE',
                    summary=f"Manager PIN approved by {sp.user.name or sp.user.email} for {request.user.name or request.user.email}: {reason}",
                    request=request,
                    actor=sp.user,
                    tenant=tenant,
                    store=store,
                    target_model='POS',
                    target_id=str(request.user.id),
                    changes={'action': action_scope, 'reason': reason, 'requested_by': request.user.name or request.user.email},
                )
                return Response({
                    'valid': True,
                    'approved_by': sp.user.name or sp.user.email,
                    'role': sp.user.role,
                    'override_token': override_token,
                    'expires_in_seconds': OVERRIDE_TTL_SECONDS,
                })

        cache.set(lock_key, fail_count + 1, timeout=900)
        record_audit_log(
            action='PIN_VERIFY_FAILED',
            summary=f"Failed Manager PIN attempt ({fail_count + 1}/5) by {request.user.name or request.user.email}: {reason}",
            request=request,
            tenant=tenant,
            store=store,
            target_model='StaffSecurityPin',
            target_id=str(request.user.id),
            changes={'action': action_scope, 'attempts': fail_count + 1},
        )
        return Response({'valid': False, 'error': 'Invalid manager PIN.'}, status=403)


class ProductBarcodesView(APIView):
    permission_classes = [IsPosCatalogAccess]

    def get(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        qs = ProductBarcode.objects.filter(tenant=tenant, is_active=True).select_related('pos_item', 'product')
        if store:
            qs = qs.filter(Q(store=store) | Q(store__isnull=True))
        if request.query_params.get('pos_item_id'):
            qs = qs.filter(pos_item_id=request.query_params['pos_item_id'])
        if request.query_params.get('product_id'):
            qs = qs.filter(product_id=request.query_params['product_id'])
        if request.query_params.get('q'):
            qs = qs.filter(barcode__icontains=request.query_params['q'])
        rows = [
            {
                'id': b.id,
                'barcode': b.barcode,
                'barcode_type': b.barcode_type,
                'is_primary': b.is_primary,
                'pos_item_id': b.pos_item_id,
                'product_id': b.product_id,
                'item_name': (b.pos_item.name if b.pos_item else (b.product.name if b.product else '—')),
            }
            for b in qs[:500]
        ]
        return Response({'barcodes': rows})

    def post(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        barcode = str(request.data.get('barcode') or '').strip()
        if not barcode:
            return Response({'error': 'barcode is required.'}, status=400)
        pos_item_id = request.data.get('pos_item_id') or None
        product_id = request.data.get('product_id') or None
        if not pos_item_id and not product_id:
            return Response({'error': 'Either pos_item_id or product_id is required.'}, status=400)

        from pos.models import PosItem
        from catalog.models import Product

        pos_item_obj = None
        prod_obj = None
        if pos_item_id:
            pi_qs = PosItem.objects.filter(id=pos_item_id, store__tenant=tenant)
            if store:
                pi_qs = pi_qs.filter(store=store)
            pos_item_obj = pi_qs.first()
            if not pos_item_obj:
                return Response({'error': 'POS item not found in your store.'}, status=404)
        if product_id:
            prod_obj = Product.objects.filter(id=product_id, tenant=tenant).first()
            if not prod_obj:
                return Response({'error': 'Product not found in your workspace.'}, status=404)

        # Cross-table barcode collision check across ProductBarcode, PosItem, and Product
        if ProductBarcode.objects.filter(tenant=tenant, barcode=barcode, is_active=True).exists():
            return Response({'error': f'Barcode {barcode} is already assigned as a secondary GTIN.'}, status=400)
        pi_clash = PosItem.objects.filter(store__tenant=tenant, barcode=barcode)
        if pos_item_obj:
            pi_clash = pi_clash.exclude(id=pos_item_obj.id)
        if pi_clash.exists():
            return Response({'error': f'Barcode {barcode} is already used as primary barcode on another POS item.'}, status=400)
        prod_clash = Product.objects.filter(tenant=tenant, barcode=barcode)
        if prod_obj:
            prod_clash = prod_clash.exclude(id=prod_obj.id)
        if prod_clash.exists():
            return Response({'error': f'Barcode {barcode} is already used as primary barcode on another catalog product.'}, status=400)

        btype = str(request.data.get('barcode_type') or 'INTERNAL').upper()
        valid_types = dict(ProductBarcode.BARCODE_TYPES)
        if btype not in valid_types:
            btype = 'INTERNAL'

        b = ProductBarcode.objects.create(
            tenant=tenant,
            store=store or (pos_item_obj.store if pos_item_obj else None),
            pos_item=pos_item_obj,
            product=prod_obj,
            barcode=barcode,
            barcode_type=btype,
            is_primary=bool(request.data.get('is_primary', False)),
        )
        return Response({'id': b.id, 'barcode': b.barcode, 'barcode_type': b.barcode_type}, status=201)


class ProductBarcodeDeleteView(APIView):
    permission_classes = [IsInventoryOrAdmin]

    def delete(self, request, pk: int):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        qs = ProductBarcode.objects.filter(id=pk, tenant=tenant)
        if store:
            qs = qs.filter(Q(store=store) | Q(store__isnull=True))
        deleted, _ = qs.delete()
        return Response({'deleted': bool(deleted)}, status=200 if deleted else 404)


class SupplierReturnsView(APIView):
    permission_classes = [IsFinanceOrInventoryOrManager]

    def get(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        qs = SupplierReturn.objects.filter(tenant=tenant).select_related('vendor').order_by('-created_at', '-id')
        if store:
            qs = qs.filter(store=store)
        try:
            page = max(1, int(request.query_params.get('page') or 1))
            page_size = max(10, min(500, int(request.query_params.get('page_size') or 200)))
        except (TypeError, ValueError):
            page, page_size = 1, 200
        total_count = qs.count()
        offset = (page - 1) * page_size
        rows = [
            {
                'id': r.id,
                'debit_note_number': r.debit_note_number,
                'vendor_id': r.vendor_id,
                'vendor_name': r.vendor.name if r.vendor else '—',
                'item_name': r.item_name,
                'barcode': r.barcode,
                'quantity': float(r.quantity),
                'unit_cost': float(r.unit_cost),
                'total_amount': float(r.total_amount),
                'reason': r.reason,
                'status': r.status,
                'created_at': r.created_at.isoformat(),
            }
            for r in qs[offset:offset + page_size]
        ]
        return Response({'supplier_returns': rows, 'count': total_count, 'page': page, 'page_size': page_size})

    def post(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        lock_err = _check_month_unlocked_safe(store, timezone.localdate(), action_label='create supplier debit note')
        if lock_err is not None:
            return lock_err

        vendor_id = request.data.get('vendor_id')
        item_name = str(request.data.get('item_name') or '').strip()
        try:
            qty = Decimal(str(request.data.get('quantity') or 0))
            cost = Decimal(str(request.data.get('unit_cost') or 0))
        except Exception:
            return Response({'error': 'Invalid quantity or unit_cost.'}, status=400)
        if not vendor_id or not item_name or qty <= 0 or cost <= 0:
            return Response({'error': 'vendor_id, item_name, positive quantity and unit_cost are required.'}, status=400)

        from vendors.models import DistributorInvoice, Vendor
        vendor = Vendor.objects.filter(id=vendor_id, tenant=tenant).first()
        if not vendor:
            return Response({'error': 'Supplier not found in your workspace.'}, status=404)

        tot = (qty * cost).quantize(Decimal('0.01'))
        pos_item_id = request.data.get('pos_item_id')
        product_id = request.data.get('product_id')
        batch_id = request.data.get('batch_id')
        invoice_id = request.data.get('distributor_invoice_id')
        barcode_str = str(request.data.get('barcode') or '').strip()

        with transaction.atomic():
            # Row-lock tenant for atomic sequential DN numbering
            Tenant.objects.select_for_update().filter(id=tenant.id).first()
            prefix = f"DN-{timezone.localdate().strftime('%Y%m')}-"
            last_sr = SupplierReturn.objects.filter(tenant=tenant, debit_note_number__startswith=prefix).order_by('-id').first()
            next_num = 1
            if last_sr:
                try:
                    next_num = int(last_sr.debit_note_number.split('-')[-1]) + 1
                except Exception:
                    next_num = SupplierReturn.objects.filter(tenant=tenant).count() + 1
            dn = f"{prefix}{next_num:04d}"

            sr = SupplierReturn.objects.create(
                tenant=tenant,
                store=store,
                vendor=vendor,
                debit_note_number=dn,
                item_name=item_name,
                barcode=barcode_str,
                quantity=qty,
                unit_cost=cost,
                total_amount=tot,
                reason=str(request.data.get('reason') or 'Damaged / Expired').strip(),
                created_by=request.user,
            )

            # 1) Optional physical stock deduction (PosItem or Inventory) so stock stays synced with GL 1200!
            stock_deducted = False
            if store and (pos_item_id or (not product_id and barcode_str)):
                from pos.models import PosItem, PosItemBatch
                pi_qs = PosItem.objects.select_for_update().filter(store=store)
                pi = pi_qs.filter(id=pos_item_id).first() if pos_item_id else pi_qs.filter(barcode=barcode_str).first()
                if pi:
                    rem = qty
                    b_qs = PosItemBatch.objects.select_for_update().filter(pos_item=pi, quantity__gt=0)
                    if batch_id:
                        b_qs = b_qs.order_by(F('id') == int(batch_id), F('expiry_date').asc(nulls_last=True))
                    else:
                        b_qs = b_qs.order_by(F('expiry_date').asc(nulls_last=True), 'created_at')
                    for b in b_qs:
                        if rem <= Decimal('0.000'):
                            break
                        take = min(b.quantity, rem)
                        b.quantity = max(Decimal('0.000'), b.quantity - take)
                        b.save(update_fields=['quantity'])
                        rem -= take
                    pi.stock_quantity = max(Decimal('0.000'), Decimal(str(pi.stock_quantity or 0)) - qty)
                    pi.save(update_fields=['stock_quantity', 'updated_at'])
                    stock_deducted = True

            if store and not stock_deducted and (product_id or barcode_str):
                from inventory.models import Inventory, StockMovement
                inv_qs = Inventory.objects.select_for_update().filter(store=store, on_hand__gt=0)
                if product_id:
                    inv_qs = inv_qs.filter(product_id=product_id)
                else:
                    inv_qs = inv_qs.filter(product__barcode=barcode_str)
                if batch_id:
                    inv_qs = inv_qs.filter(batch_id=batch_id)
                rem = qty
                for inv in inv_qs.order_by(F('batch__expiry_date').asc(nulls_last=True), 'id'):
                    if rem <= Decimal('0.000'):
                        break
                    avail = max(Decimal('0.000'), Decimal(str(inv.on_hand)) - Decimal(str(inv.reserved or 0)))
                    take = min(avail, rem)
                    if take <= Decimal('0.000'):
                        continue
                    inv.on_hand = max(Decimal('0.000'), Decimal(str(inv.on_hand)) - take)
                    if inv.quarantined and inv.quarantined > inv.on_hand:
                        inv.quarantined = inv.on_hand
                    inv.save(update_fields=['on_hand', 'quarantined'])
                    StockMovement.objects.create(
                        inventory=inv,
                        movement_type='DAMAGE',
                        quantity=-take,
                        reference_id=f'RTV_DN:{dn}',
                        performed_by=request.user,
                    )
                    rem -= take
                    stock_deducted = True

            # 2) Optional DistributorInvoice AP sub-ledger credit reduction
            invoice_adjusted = False
            if invoice_id:
                inv_obj = DistributorInvoice.objects.select_for_update().filter(
                    id=invoice_id, vendor=vendor
                ).first()
                if inv_obj and (not store or inv_obj.store_id == store.id):
                    credit_apply = min(tot, inv_obj.remaining_amount)
                    if credit_apply > Decimal('0.00'):
                        inv_obj.paid_amount = (inv_obj.paid_amount + credit_apply).quantize(Decimal('0.01'))
                        inv_obj.notes = (f"{inv_obj.notes}\n" if inv_obj.notes else '') + f"Adjusted via Debit Note {dn} (-Rs.{credit_apply})"
                        inv_obj.save()
                        invoice_adjusted = True

            # 3) Balanced Double-Entry Debit Note: Dr Accounts Payable (2000), Cr Inventory Asset (1200)
            coa = ensure_default_coa(tenant, store)
            post_journal(
                tenant=tenant,
                store=store,
                reference_type='DEBIT_NOTE',
                reference_id=str(sr.id),
                description=f"Debit Note {dn}: {item_name}",
                lines=[
                    {'account': coa['2000'], 'debit': tot, 'credit': 0, 'narration': dn},
                    {'account': coa['1200'], 'debit': 0, 'credit': tot, 'narration': item_name},
                ],
                created_by=request.user,
            )
            record_audit_log(
                action='SUPPLIER_DEBIT_NOTE',
                summary=f'Created Debit Note {dn} for {vendor.name} (Rs.{tot})',
                request=request,
                tenant=tenant,
                store=store,
                target_model='SupplierReturn',
                target_id=str(sr.id),
                changes={'stock_deducted': stock_deducted, 'invoice_adjusted': invoice_adjusted},
            )
        return Response({
            'id': sr.id,
            'debit_note_number': dn,
            'total_amount': float(tot),
            'stock_deducted': stock_deducted,
            'invoice_adjusted': invoice_adjusted,
        }, status=201)


class FinancialStatementsView(APIView):
    permission_classes = [IsAccountantOrAdmin]

    def get(self, request):
        tenant, store, err = _resolve_scope(request)
        if err:
            return err
        from_date = (request.query_params.get('from_date') or request.query_params.get('start_date') or '').strip() or None
        to_date = (request.query_params.get('to_date') or request.query_params.get('end_date') or request.query_params.get('as_of_date') or '').strip() or None
        return Response(compute_financial_statements(tenant, store, from_date=from_date, to_date=to_date))
