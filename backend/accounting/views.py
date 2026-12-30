"""REST API views for Double-Entry Accounting & General Ledger."""
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from django.utils import timezone

from warehouse.models import Store, Tenant
from .models import Account, JournalEntry
from .services import (
    compute_financial_statements,
    compute_trial_balance,
    ensure_default_coa,
    post_journal,
    sync_operations_to_ledger,
)


def _resolve_scope(request):
    tenant = getattr(request.user, 'tenant', None) or Tenant.objects.first()
    raw_sid = request.query_params.get('store_id') or request.data.get('store_id') or getattr(request.user, 'store_id', None)
    store = Store.objects.filter(id=raw_sid).first() if raw_sid else Store.objects.filter(tenant=tenant).first()
    if store and not tenant:
        tenant = store.tenant
    return tenant, store


class AccountsListCreateView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        tenant, store = _resolve_scope(request)
        if not tenant:
            return Response({'accounts': []})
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
        tenant, store = _resolve_scope(request)
        code = str(request.data.get('code') or '').strip()
        name = str(request.data.get('name') or '').strip()
        atype = str(request.data.get('account_type') or 'EXPENSE').upper()
        if not (code and name) or atype not in dict(Account.ACCOUNT_TYPES):
            return Response({'error': 'Valid code, name, and account_type are required.'}, status=400)
        if Account.objects.filter(tenant=tenant, store=store, code=code).exists():
            return Response({'error': f'Account code {code} already exists.'}, status=400)
        acc = Account.objects.create(
            tenant=tenant,
            store=store,
            code=code,
            name=name,
            account_type=atype,
            opening_balance=request.data.get('opening_balance') or 0,
        )
        return Response({'id': acc.id, 'code': acc.code, 'name': acc.name, 'account_type': acc.account_type}, status=201)


class JournalsListCreateView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        tenant, store = _resolve_scope(request)
        if not tenant:
            return Response({'journals': []})
        ensure_default_coa(tenant, store)
        qs = JournalEntry.objects.filter(tenant=tenant, store=store).prefetch_related('lines__account')[:150]
        data = []
        for j in qs:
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
        return Response({'journals': data})

    def post(self, request):
        tenant, store = _resolve_scope(request)
        ensure_default_coa(tenant, store)
        desc = str(request.data.get('description') or '').strip()
        raw_lines = request.data.get('lines') or []
        if not desc or not isinstance(raw_lines, list):
            return Response({'error': 'description and lines[] are required.'}, status=400)
        resolved_lines = []
        for ln in raw_lines:
            acc = None
            if ln.get('account_id'):
                acc = Account.objects.filter(id=ln['account_id'], tenant=tenant).first()
            elif ln.get('account_code'):
                acc = Account.objects.filter(code=str(ln['account_code']), tenant=tenant, store=store).first()
            if not acc:
                return Response({'error': f"Account not found: {ln}"}, status=400)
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
                entry_date=request.data.get('entry_date') or timezone.localdate(),
                reference_type='MANUAL',
                description=desc,
                lines=resolved_lines,
                created_by=request.user,
            )
            return Response({'id': je.id, 'entry_number': je.entry_number}, status=201)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=400)


class JournalReverseView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk: int):
        tenant, store = _resolve_scope(request)
        orig = JournalEntry.objects.filter(id=pk, tenant=tenant).prefetch_related('lines__account').first()
        if not orig:
            return Response({'error': 'Journal entry not found.'}, status=404)
        if orig.is_reversed:
            return Response({'error': 'Journal entry is already reversed.'}, status=400)
        rev_lines = [
            {'account': ln.account, 'debit': ln.credit, 'credit': ln.debit, 'narration': f"Reversal of {orig.entry_number}"}
            for ln in orig.lines.all()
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
        return Response({'id': rev.id, 'entry_number': rev.entry_number}, status=201)


class SyncOperationsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        tenant, store = _resolve_scope(request)
        if not tenant:
            return Response({'error': 'Tenant not resolved.'}, status=400)
        res = sync_operations_to_ledger(tenant, store, user=request.user)
        return Response({'success': True, 'posted': res})


class TrialBalanceView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        tenant, store = _resolve_scope(request)
        if not tenant:
            return Response({'accounts': [], 'total_debit': 0, 'total_credit': 0, 'is_balanced': True})
        return Response(compute_trial_balance(tenant, store))


from decimal import Decimal
from django.contrib.auth.hashers import check_password, make_password
from .models import Account, JournalEntry, ProductBarcode, StaffSecurityPin, SupplierReturn


class SetSecurityPinView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        pin = str(request.data.get('pin') or '').strip()
        if not pin.isdigit() or not (4 <= len(pin) <= 6):
            return Response({'error': 'PIN must be 4 to 6 digits.'}, status=400)
        target_user = request.user
        target_uid = request.data.get('user_id')
        if target_uid and str(target_uid) != str(request.user.id):
            if getattr(request.user, 'role', '') not in ('ADMIN', 'CEO') and not request.user.is_superuser:
                return Response({'error': 'Only Admin/CEO can set PINs for other staff members.'}, status=403)
            from django.contrib.auth import get_user_model
            U = get_user_model()
            tenant, _ = _resolve_scope(request)
            qs = U.objects.filter(id=target_uid)
            if tenant and not request.user.is_superuser:
                qs = qs.filter(tenant=tenant)
            found = qs.first()
            if not found:
                return Response({'error': 'Target staff member not found in your store.'}, status=404)
            target_user = found
        obj, _ = StaffSecurityPin.objects.update_or_create(
            user=target_user,
            defaults={'pin_hash': make_password(pin)},
        )
        return Response({'success': True, 'user_id': target_user.id, 'updated_at': obj.updated_at})


class VerifyManagerPinView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        pin = str(request.data.get('pin') or '').strip()
        reason = str(request.data.get('reason') or 'POS override').strip()
        if not pin.isdigit():
            return Response({'valid': False, 'error': 'Invalid PIN format.'}, status=400)
        allowed_roles = ('ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR')
        tenant, store = _resolve_scope(request)
        pins = StaffSecurityPin.objects.select_related('user').filter(user__role__in=allowed_roles, user__is_active=True)
        if tenant:
            pins = pins.filter(user__tenant=tenant)
        for sp in pins:
            if check_password(pin, sp.pin_hash):
                try:
                    from core.models import AuditLog
                    tenant, store = _resolve_scope(request)
                    AuditLog.objects.create(
                        tenant=tenant,
                        store=store,
                        actor=sp.user,
                        actor_role=sp.user.role,
                        action='OVERRIDE',
                        target_model='POS',
                        summary=f"Manager PIN approved ({request.user.name or request.user.email}): {reason}",
                    )
                except Exception:
                    pass
                return Response({'valid': True, 'approved_by': sp.user.name or sp.user.email, 'role': sp.user.role})
        return Response({'valid': False, 'error': 'Invalid manager PIN.'}, status=403)


class ProductBarcodesView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        tenant, store = _resolve_scope(request)
        qs = ProductBarcode.objects.filter(tenant=tenant, is_active=True).select_related('pos_item', 'product')
        if request.query_params.get('pos_item_id'):
            qs = qs.filter(pos_item_id=request.query_params['pos_item_id'])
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
            for b in qs[:300]
        ]
        return Response({'barcodes': rows})

    def post(self, request):
        tenant, store = _resolve_scope(request)
        barcode = str(request.data.get('barcode') or '').strip()
        if not barcode:
            return Response({'error': 'barcode is required.'}, status=400)
        if ProductBarcode.objects.filter(tenant=tenant, barcode=barcode).exists():
            return Response({'error': f'Barcode {barcode} already exists.'}, status=400)
        b = ProductBarcode.objects.create(
            tenant=tenant,
            store=store,
            pos_item_id=request.data.get('pos_item_id') or None,
            product_id=request.data.get('product_id') or None,
            barcode=barcode,
            barcode_type=str(request.data.get('barcode_type') or 'INTERNAL').upper(),
            is_primary=bool(request.data.get('is_primary', False)),
        )
        return Response({'id': b.id, 'barcode': b.barcode, 'barcode_type': b.barcode_type}, status=201)


class ProductBarcodeDeleteView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def delete(self, request, pk: int):
        tenant, _ = _resolve_scope(request)
        deleted, _ = ProductBarcode.objects.filter(id=pk, tenant=tenant).delete()
        return Response({'deleted': bool(deleted)}, status=200 if deleted else 404)


class SupplierReturnsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        tenant, store = _resolve_scope(request)
        qs = SupplierReturn.objects.filter(tenant=tenant).select_related('vendor')
        if store:
            qs = qs.filter(store=store)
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
            for r in qs[:200]
        ]
        return Response({'supplier_returns': rows})

    def post(self, request):
        tenant, store = _resolve_scope(request)
        vendor_id = request.data.get('vendor_id')
        item_name = str(request.data.get('item_name') or '').strip()
        try:
            qty = Decimal(str(request.data.get('quantity') or 0))
            cost = Decimal(str(request.data.get('unit_cost') or 0))
        except Exception:
            return Response({'error': 'Invalid quantity or unit_cost.'}, status=400)
        if not vendor_id or not item_name or qty <= 0 or cost <= 0:
            return Response({'error': 'vendor_id, item_name, positive quantity and unit_cost are required.'}, status=400)
        tot = (qty * cost).quantize(Decimal('0.01'))
        cnt = SupplierReturn.objects.filter(tenant=tenant).count() + 1
        dn = f"DN-{timezone.localdate().strftime('%Y%m')}-{cnt:04d}"
        sr = SupplierReturn.objects.create(
            tenant=tenant,
            store=store,
            vendor_id=vendor_id,
            debit_note_number=dn,
            item_name=item_name,
            barcode=str(request.data.get('barcode') or '').strip(),
            quantity=qty,
            unit_cost=cost,
            total_amount=tot,
            reason=str(request.data.get('reason') or 'Damaged / Expired').strip(),
            created_by=request.user,
        )
        # Also post balanced double-entry Debit Note: Dr Accounts Payable (2000), Cr Inventory Asset (1200)
        try:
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
        except Exception:
            pass
        return Response({'id': sr.id, 'debit_note_number': dn, 'total_amount': float(tot)}, status=201)


class FinancialStatementsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        tenant, store = _resolve_scope(request)
        if not tenant:
            return Response({'profit_loss': {}, 'balance_sheet': {}, 'trial_balance': {}})
        return Response(compute_financial_statements(tenant, store))
