"""Double-Entry Accounting services: Default COA, balanced posting, operational sync & reports."""
from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Sum
from django.utils import timezone

from .models import Account, JournalEntry, JournalLine

DEFAULT_COA = [
    ('1000', 'POS Cash Drawer', 'ASSET', True),
    ('1005', 'Store Safe (Cash Vault)', 'ASSET', True),
    ('1010', 'Bank / UPI Account', 'ASSET', True),
    ('1100', 'Accounts Receivable (Pay Later)', 'ASSET', True),
    ('1200', 'Inventory Asset', 'ASSET', True),
    ('1300', 'GST Input Tax Credit (CGST)', 'ASSET', True),
    ('1310', 'GST Input Tax Credit (SGST)', 'ASSET', True),
    ('1320', 'GST Input Tax Credit (IGST)', 'ASSET', True),
    ('2000', 'Accounts Payable (Vendors)', 'LIABILITY', True),
    ('2100', 'GST Output Payable (CGST)', 'LIABILITY', True),
    ('2110', 'GST Output Payable (SGST)', 'LIABILITY', True),
    ('2200', 'Customer Wallet Liability', 'LIABILITY', True),
    ('3000', 'Owner Capital', 'EQUITY', True),
    ('3100', 'Owner Drawings', 'EQUITY', True),
    ('4000', 'Sales Revenue', 'REVENUE', True),
    ('4100', 'Sales Returns & Allowances', 'REVENUE', True),
    ('4200', 'Other Income / Carry Bag', 'REVENUE', True),
    ('5000', 'Cost of Goods Sold (COGS)', 'EXPENSE', True),
    ('5100', 'Store Operating Expenses', 'EXPENSE', True),
    ('5200', 'Staff Salaries & Payroll', 'EXPENSE', True),
    ('5300', 'Damaged / Expired Stock Loss', 'EXPENSE', True),
    ('5400', 'Cash Over / Short Variance', 'EXPENSE', True),
]


def _q2(val) -> Decimal:
    try:
        return Decimal(str(val or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal('0.00')


def _local_date_of(dt_or_date):
    if dt_or_date is None:
        return timezone.localdate()
    if hasattr(dt_or_date, 'tzinfo'):
        if timezone.is_aware(dt_or_date):
            return timezone.localtime(dt_or_date).date()
        return dt_or_date.date()
    return dt_or_date


def ensure_default_coa(tenant, store=None) -> dict[str, Account]:
    """Ensure standard Indian retail Chart of Accounts exists for (tenant, store) in 1-2 SQL queries."""
    existing = {
        a.code: a
        for a in Account.objects.filter(tenant=tenant, store=store, code__in=[c for c, *_ in DEFAULT_COA])
    }
    missing = [
        Account(tenant=tenant, store=store, code=code, name=name, account_type=atype, is_system=is_sys)
        for code, name, atype, is_sys in DEFAULT_COA
        if code not in existing
    ]
    if missing:
        Account.objects.bulk_create(missing, ignore_conflicts=True)
        existing = {
            a.code: a
            for a in Account.objects.filter(tenant=tenant, store=store, code__in=[c for c, *_ in DEFAULT_COA])
        }
    return existing


def _next_entry_number(tenant, store=None) -> str:
    prefix = f"JV-{timezone.localdate().strftime('%Y%m')}"
    last_num = (
        JournalEntry.objects.select_for_update()
        .filter(tenant=tenant, entry_number__startswith=prefix)
        .order_by('-entry_number')
        .values_list('entry_number', flat=True)
        .first()
    )
    next_seq = 1
    if last_num:
        tail = str(last_num).rsplit('-', 1)[-1]
        if tail.isdigit():
            next_seq = int(tail) + 1
    return f"{prefix}-{next_seq:04d}"


@transaction.atomic
def post_journal(
    *,
    tenant,
    store=None,
    entry_date=None,
    reference_type: str = 'MANUAL',
    reference_id: str = '',
    description: str,
    lines: list[dict],
    created_by=None,
) -> JournalEntry:
    """Create a strictly balanced double-entry journal (sum(debit) == sum(credit) > 0)."""
    norm_lines = []
    tot_dr = Decimal('0.00')
    tot_cr = Decimal('0.00')
    for ln in lines:
        dr = _q2(ln.get('debit'))
        cr = _q2(ln.get('credit'))
        if dr < 0 or cr < 0:
            raise ValueError("Debit and Credit amounts must be non-negative.")
        if dr == 0 and cr == 0:
            continue
        if dr > 0 and cr > 0:
            raise ValueError("A single journal line cannot have both Debit and Credit > 0.")
        tot_dr += dr
        tot_cr += cr
        norm_lines.append((ln['account'], dr, cr, str(ln.get('narration') or '')[:200]))

    if not norm_lines or tot_dr <= 0:
        raise ValueError("Journal entry must contain at least one non-zero line.")
    if tot_dr != tot_cr:
        raise ValueError(f"Unbalanced journal entry: Total Debit ({tot_dr}) != Total Credit ({tot_cr}).")

    je = JournalEntry.objects.create(
        tenant=tenant,
        store=store,
        entry_number=_next_entry_number(tenant, store),
        entry_date=entry_date or timezone.localdate(),
        reference_type=reference_type,
        reference_id=str(reference_id or ''),
        description=str(description)[:255],
        is_posted=True,
        created_by=created_by,
    )
    JournalLine.objects.bulk_create([
        JournalLine(journal=je, account=acc, debit=dr, credit=cr, narration=nar)
        for acc, dr, cr, nar in norm_lines
    ])
    return je


def _payment_method_account(coa: dict, pm_raw: str) -> Account:
    pm = str(pm_raw or 'CASH').upper().strip()
    if pm in ('CASH', 'COD', 'CASH_DRAWER', 'STAFF_PAID'):
        return coa['1000']
    if pm in ('STORE_SAFE', 'PETTY_CASH'):
        return coa['1005']
    if pm in ('PAY_LATER', 'STORE_CREDIT', 'CREDIT'):
        return coa['1100']
    if pm == 'WALLET':
        return coa['2200']
    return coa['1010']


@transaction.atomic
def sync_operations_to_ledger(tenant, store=None, user=None) -> dict:
    """
    Idempotently post ALL retail operations into Double-Entry Books:
      1. Completed/Delivered Orders (+ COGS & GST)
      2. Cancelled Order Auto-Reversals (for orders previously posted as ORDER)
      3. Customer Returns & Exchanges (4100 + GST + Refund/AR + Restock/Damage COGS)
      4. Store Operating Expenses (excluding payroll-linked duplicates)
      5. Inbound Transport Freight Expenses
      6. 3-Tier Treasury Transfers (Drawer 1000 <-> Safe 1005 <-> Bank 1010 / Drawings / Capital)
      7. Staff Payroll & Advances
      8. Customer Pay Later Recoveries (store-isolated!)
      9. Distributor Purchase Invoices (1200 / 2000) & Vendor Payments (2000 / Cash-Safe-Bank)
     10. Consignment Partner Settlements (2000 / Cash-Bank)
     11. Closed POS Shift Over/Short Cash Variances (5400 <-> 1000)
    """
    from warehouse.models import Store, Tenant
    from orders.models import (
        CustomerReturnExchange,
        Order,
        POSShift,
        PayLaterLedger,
    )
    from orders.gst_utils import compute_order_gst_breakdown
    from core.models import (
        CashBankTransfer,
        InboundTransportExpense,
        StaffPayrollEntry,
        StoreExpense,
    )
    from vendors.models import DistributorInvoice, VendorSettlement

    # Serialize concurrent ledger syncs per store/tenant
    if store is not None:
        Store.objects.select_for_update().filter(id=store.id).first()
    elif tenant is not None:
        Tenant.objects.select_for_update().filter(id=tenant.id).first()

    coa = ensure_default_coa(tenant, store)
    created = {
        'orders': 0,
        'order_cancellations': 0,
        'returns': 0,
        'expenses': 0,
        'freight': 0,
        'transfers': 0,
        'payroll': 0,
        'recoveries': 0,
        'distributor_invoices': 0,
        'distributor_payments': 0,
        'vendor_settlements': 0,
        'shift_variances': 0,
    }

    def _posted_id_set(ref_type: str) -> set[int]:
        raw = JournalEntry.objects.filter(
            tenant=tenant, store=store, reference_type=ref_type
        ).values_list('reference_id', flat=True)
        return {int(x) for x in raw if str(x).isdigit()}

    # 1. Orders -> Dr Cash/Bank/Receivable/Wallet, Cr Sales Revenue + Carry Bag + CGST + SGST (and COGS / Inventory)
    posted_orders = _posted_id_set('ORDER')
    orders_qs = (
        Order.objects.filter(status__in=['COMPLETED', 'DELIVERED', 'PAID'])
        .exclude(id__in=posted_orders)
        .select_related('store')
        .prefetch_related('items__product__parent_product', 'items__pos_item', 'payments')
    )
    if store is not None:
        orders_qs = orders_qs.filter(store=store)
    else:
        orders_qs = orders_qs.filter(store__tenant=tenant)

    for o in orders_qs.order_by('id').iterator(chunk_size=250):
        total = _q2(o.total_amount)
        if total <= 0:
            continue
        gst_bd = compute_order_gst_breakdown(o)
        cgst = _q2(gst_bd.get('total_cgst') or 0)
        sgst = _q2(gst_bd.get('total_sgst') or 0)
        gst_tot = cgst + sgst
        if gst_tot > total:
            gst_tot = Decimal('0.00')
            cgst = sgst = Decimal('0.00')
        carry_fee = _q2(getattr(o, 'handling_fee', 0) or 0)
        if carry_fee < 0 or carry_fee > (total - gst_tot):
            carry_fee = Decimal('0.00')
        sales_net = total - gst_tot - carry_fee

        lines = []
        pays = list(o.payments.all())
        if pays:
            rem = total
            for idx, p in enumerate(pays):
                amt = _q2(p.amount)
                if idx == len(pays) - 1 and abs(amt - rem) <= Decimal('0.05'):
                    amt = rem
                rem -= amt
                pm = str(p.payment_method or '').upper()
                acc = _payment_method_account(coa, pm)
                lines.append({'account': acc, 'debit': amt, 'credit': 0, 'narration': pm})
            if rem > Decimal('0.00'):
                lines.append({'account': coa['1000'], 'debit': rem, 'credit': 0, 'narration': 'Rounding/Balance'})
        else:
            pm = str(o.payment_method or 'CASH').upper()
            acc = _payment_method_account(coa, pm)
            lines.append({'account': acc, 'debit': total, 'credit': 0, 'narration': pm})

        if sales_net > 0:
            lines.append({'account': coa['4000'], 'debit': 0, 'credit': sales_net, 'narration': o.invoice_number or o.order_id})
        if carry_fee > 0:
            lines.append({'account': coa['4200'], 'debit': 0, 'credit': carry_fee, 'narration': 'Carry Bag / Handling'})
        if cgst > 0:
            lines.append({'account': coa['2100'], 'debit': 0, 'credit': cgst, 'narration': 'CGST Output'})
        if sgst > 0:
            lines.append({'account': coa['2110'], 'debit': 0, 'credit': sgst, 'narration': 'SGST Output'})

        order_cogs = Decimal('0.00')
        for oi in o.items.all():
            if getattr(oi, 'is_cancelled', False):
                continue
            c_unit = _q2(getattr(oi, 'cost_price', 0) or 0)
            q_unit = Decimal(str(getattr(oi, 'quantity', 0) or 0))
            if c_unit > 0 and q_unit > 0:
                order_cogs += _q2(c_unit * q_unit)
        if order_cogs > 0:
            lines.append({'account': coa['5000'], 'debit': order_cogs, 'credit': 0, 'narration': 'COGS'})
            lines.append({'account': coa['1200'], 'debit': 0, 'credit': order_cogs, 'narration': 'Inventory Sold'})

        post_journal(
            tenant=tenant,
            store=store,
            entry_date=_local_date_of(o.created_at),
            reference_type='ORDER',
            reference_id=str(o.id),
            description=f"Sale {o.invoice_number or o.order_id}",
            lines=lines,
            created_by=user,
        )
        created['orders'] += 1
        posted_orders.add(o.id)

    # 2. Cancelled Order Auto-Reversals (reverse any previously posted ORDER journal that is now CANCELLED)
    posted_cancels = _posted_id_set('ORDER_CANCEL_REV')
    if posted_orders:
        cancelled_qs = Order.objects.filter(
            id__in=posted_orders, status='CANCELLED'
        ).exclude(id__in=posted_cancels)
        if store is not None:
            cancelled_qs = cancelled_qs.filter(store=store)
        else:
            cancelled_qs = cancelled_qs.filter(store__tenant=tenant)

        for co in cancelled_qs.order_by('id'):
            orig_je = (
                JournalEntry.objects.filter(
                    tenant=tenant, store=store, reference_type='ORDER', reference_id=str(co.id), is_reversed=False
                )
                .prefetch_related('lines__account')
                .first()
            )
            if not orig_je:
                continue
            rev_lines = [
                {
                    'account': ln.account,
                    'debit': ln.credit,
                    'credit': ln.debit,
                    'narration': f"Void Reversal: {ln.narration}"[:200],
                }
                for ln in orig_je.lines.all()
            ]
            if rev_lines:
                post_journal(
                    tenant=tenant,
                    store=store,
                    entry_date=_local_date_of(co.updated_at or co.created_at),
                    reference_type='ORDER_CANCEL_REV',
                    reference_id=str(co.id),
                    description=f"Void Reversal: {co.invoice_number or co.order_id}",
                    lines=rev_lines,
                    created_by=user,
                )
                orig_je.is_reversed = True
                orig_je.save(update_fields=['is_reversed'])
                created['order_cancellations'] += 1

    # 3. Customer Returns -> Dr Sales Returns (4100) + GST Output Reversal, Cr Cash/Bank/AR/Wallet; restock/damage COGS
    posted_returns = _posted_id_set('RETURN')
    ret_qs = (
        CustomerReturnExchange.objects.filter(action='RETURN', refund_amount__gt=0)
        .exclude(id__in=posted_returns)
        .select_related('order', 'order_item__product', 'order_item__pos_item')
    )
    if store is not None:
        ret_qs = ret_qs.filter(order__store=store)
    else:
        ret_qs = ret_qs.filter(order__store__tenant=tenant)

    for ret in ret_qs.order_by('id').iterator(chunk_size=250):
        amt = _q2(ret.refund_amount)
        if amt <= 0:
            continue
        oi = ret.order_item
        gst_rate = Decimal('0')
        if oi and oi.product and getattr(oi.product, 'gst_rate', None):
            gst_rate = Decimal(str(oi.product.gst_rate))
        elif oi and oi.pos_item and getattr(oi.pos_item, 'gst_rate', None):
            gst_rate = Decimal(str(oi.pos_item.gst_rate))

        cgst = sgst = Decimal('0.00')
        if gst_rate > 0 and getattr(ret.order.store, 'gstin', None):
            taxable = (amt / (Decimal('1') + gst_rate / Decimal('100'))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            gst_tot = amt - taxable
            cgst = (gst_tot / Decimal('2')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            sgst = gst_tot - cgst
        net_ret = amt - cgst - sgst

        # Determine refund destination account (Pay Later credit vs Cash/Online)
        pm = str(getattr(ret.order, 'payment_method', 'CASH') or 'CASH').upper()
        has_pl_rev = PayLaterLedger.objects.filter(
            order_id=ret.order_id, type='CREDIT', description__istartswith='Return/Refund'
        ).exists()
        cr_acc = coa['1100'] if has_pl_rev else _payment_method_account(coa, pm)

        lines = []
        if net_ret > 0:
            lines.append({'account': coa['4100'], 'debit': net_ret, 'credit': 0, 'narration': f"Return #{ret.id}"})
        if cgst > 0:
            lines.append({'account': coa['2100'], 'debit': cgst, 'credit': 0, 'narration': 'CGST Return Reversal'})
        if sgst > 0:
            lines.append({'account': coa['2110'], 'debit': sgst, 'credit': 0, 'narration': 'SGST Return Reversal'})
        lines.append({'account': cr_acc, 'debit': 0, 'credit': amt, 'narration': f"Refund {ret.order.invoice_number or ret.order.order_id}"})

        # Reverse COGS: good condition -> Dr 1200 Inventory Asset; damaged/expired -> Dr 5300 Loss
        if oi and getattr(oi, 'cost_price', None):
            ret_cogs = _q2(Decimal(str(oi.cost_price)) * Decimal(str(ret.quantity or 0)))
            if ret_cogs > 0:
                cond = str(getattr(ret, 'condition', 'GOOD') or 'GOOD').upper()
                inv_or_loss = coa['5300'] if cond in ('DAMAGED', 'EXPIRED', 'DEFECTIVE') else coa['1200']
                lines.append({'account': inv_or_loss, 'debit': ret_cogs, 'credit': 0, 'narration': f"Return {cond}"})
                lines.append({'account': coa['5000'], 'debit': 0, 'credit': ret_cogs, 'narration': 'COGS Reversal'})

        post_journal(
            tenant=tenant,
            store=store,
            entry_date=_local_date_of(ret.created_at),
            reference_type='RETURN',
            reference_id=str(ret.id),
            description=f"Customer Return #{ret.id} ({ret.order.invoice_number or ret.order.order_id})",
            lines=lines,
            created_by=user,
        )
        created['returns'] += 1

    # 4. Store Expenses -> Dr Expense, Cr Drawer (1000), Store Safe (1005), or Bank/UPI (1010)
    payroll_linked_exp_ids = set(
        StaffPayrollEntry.objects.filter(linked_expense__isnull=False).values_list('linked_expense_id', flat=True)
    )
    posted_exps = _posted_id_set('EXPENSE')
    exp_qs = StoreExpense.objects.exclude(id__in=posted_exps).exclude(id__in=payroll_linked_exp_ids)
    if store is not None:
        exp_qs = exp_qs.filter(store=store)
    else:
        exp_qs = exp_qs.filter(Q(store__tenant=tenant) | Q(store__isnull=True, category__tenant=tenant))

    for e in exp_qs.order_by('id').iterator(chunk_size=250):
        pay_status = str(getattr(e, 'payment_status', 'PAID') or 'PAID').upper()
        if pay_status == 'PENDING':
            continue
        raw_amt = getattr(e, 'paid_amount', None) if pay_status == 'PARTIAL' else e.amount
        amt = _q2(raw_amt if raw_amt is not None else e.amount)
        if amt <= 0:
            continue
        pmode = str(getattr(e, 'payment_mode', 'CASH_DRAWER') or 'CASH_DRAWER').upper()
        cr_acc = _payment_method_account(coa, pmode)
        post_journal(
            tenant=tenant,
            store=store,
            entry_date=getattr(e, 'expense_date', None) or timezone.localdate(),
            reference_type='EXPENSE',
            reference_id=str(e.id),
            description=f"Expense: {e.title}",
            lines=[
                {'account': coa['5100'], 'debit': amt, 'credit': 0, 'narration': e.title},
                {'account': cr_acc, 'debit': 0, 'credit': amt, 'narration': pmode},
            ],
            created_by=user,
        )
        created['expenses'] += 1

    # 5. Inbound Transport Freight -> Dr 5100 Operating Expenses, Cr Drawer/Safe/Bank
    posted_freight = _posted_id_set('FREIGHT')
    freight_qs = InboundTransportExpense.objects.exclude(id__in=posted_freight)
    if store is not None:
        freight_qs = freight_qs.filter(store=store)
    else:
        freight_qs = freight_qs.filter(store__tenant=tenant)

    for fr in freight_qs.order_by('id').iterator(chunk_size=250):
        amt = _q2(fr.amount)
        if amt <= 0:
            continue
        pmode = str(getattr(fr, 'payment_mode', 'CASH') or 'CASH').upper()
        cr_acc = _payment_method_account(coa, pmode)
        post_journal(
            tenant=tenant,
            store=store,
            entry_date=getattr(fr, 'trip_date', None) or timezone.localdate(),
            reference_type='FREIGHT',
            reference_id=str(fr.id),
            description=f"Inbound Freight ({fr.vehicle_type or 'Transport'})",
            lines=[
                {'account': coa['5100'], 'debit': amt, 'credit': 0, 'narration': fr.notes or fr.vehicle_number or 'Freight'},
                {'account': cr_acc, 'debit': 0, 'credit': amt, 'narration': pmode},
            ],
            created_by=user,
        )
        created['freight'] += 1

    # 6. 3-Tier Treasury Transfers: Drawer (1000) <-> Store Safe (1005) <-> Bank (1010) / Drawings / Capital
    posted_txs = _posted_id_set('TRANSFER')
    tx_qs = CashBankTransfer.objects.exclude(id__in=posted_txs)
    if store is not None:
        tx_qs = tx_qs.filter(store=store)
    else:
        tx_qs = tx_qs.filter(store__tenant=tenant)

    for t in tx_qs.order_by('id').iterator(chunk_size=250):
        amt = _q2(t.amount)
        if amt <= 0:
            continue
        tt = str(t.transfer_type or '').upper()
        am = str(t.account_mode or 'CASH_DRAWER').upper()
        mode_acc = coa['1010'] if am == 'BANK' else (coa['1005'] if am == 'STORE_SAFE' else coa['1000'])
        if tt == 'SAFE_DROP':
            dr_acc, cr_acc = coa['1005'], coa['1000']
        elif tt == 'SAFE_TO_BANK':
            dr_acc, cr_acc = coa['1010'], coa['1005']
        elif tt == 'SAFE_TO_DRAWER':
            dr_acc, cr_acc = coa['1000'], coa['1005']
        elif tt == 'BANK_TO_SAFE':
            dr_acc, cr_acc = coa['1005'], coa['1010']
        elif tt == 'CASH_TO_BANK':
            dr_acc, cr_acc = coa['1010'], coa['1000']
        elif tt == 'BANK_TO_CASH':
            dr_acc, cr_acc = coa['1000'], coa['1010']
        elif tt == 'OWNER_DRAWING':
            dr_acc, cr_acc = coa['3100'], mode_acc
        elif tt == 'CAPITAL_ADDED':
            dr_acc, cr_acc = mode_acc, coa['3000']
        else:
            continue
        post_journal(
            tenant=tenant,
            store=store,
            entry_date=getattr(t, 'transfer_date', None) or timezone.localdate(),
            reference_type='TRANSFER',
            reference_id=str(t.id),
            description=f"Transfer: {tt.replace('_', ' ').title()}",
            lines=[
                {'account': dr_acc, 'debit': amt, 'credit': 0, 'narration': t.notes or tt},
                {'account': cr_acc, 'debit': 0, 'credit': amt, 'narration': t.notes or tt},
            ],
            created_by=user,
        )
        created['transfers'] += 1

    # 7. Staff Payroll -> Dr Salaries (5200), Cr Drawer/Safe/Bank
    posted_pr = _posted_id_set('PAYROLL')
    pr_qs = StaffPayrollEntry.objects.exclude(id__in=posted_pr)
    if store is not None:
        pr_qs = pr_qs.filter(store=store)
    else:
        pr_qs = pr_qs.filter(store__tenant=tenant)

    for p in pr_qs.order_by('id').iterator(chunk_size=250):
        amt = _q2(p.paid_amount)
        if amt <= 0:
            continue
        pmode = str(getattr(p, 'payment_mode', 'CASH_DRAWER') or 'CASH_DRAWER').upper()
        cr_acc = _payment_method_account(coa, pmode)
        post_journal(
            tenant=tenant,
            store=store,
            entry_date=getattr(p, 'entry_date', None) or timezone.localdate(),
            reference_type='PAYROLL',
            reference_id=str(p.id),
            description=f"Payroll: {p.entry_type} ({p.billing_period})",
            lines=[
                {'account': coa['5200'], 'debit': amt, 'credit': 0, 'narration': p.billing_period},
                {'account': cr_acc, 'debit': 0, 'credit': amt, 'narration': pmode},
            ],
            created_by=user,
        )
        created['payroll'] += 1

    # 8. Customer Pay Later Recoveries (store-isolated!) -> Dr Cash/Bank, Cr AR (1100)
    posted_rec = _posted_id_set('PAY_LATER_RECOVERY')
    rec_qs = (
        PayLaterLedger.objects.filter(type='CREDIT', customer__tenant=tenant)
        .exclude(id__in=posted_rec)
        .exclude(description__istartswith='Return/Refund')
        .exclude(description__icontains='Reversed')
        .exclude(description__icontains='Order Void/Cancel')
        .exclude(description__icontains='Partial Cancel')
    )
    if store is not None:
        store_cust_ids = PayLaterLedger.objects.filter(
            type='DEBIT', order__store=store
        ).values_list('customer_id', flat=True).distinct()
        other_store_cust_ids = PayLaterLedger.objects.filter(
            type='DEBIT', order__isnull=False
        ).exclude(order__store=store).values_list('customer_id', flat=True).distinct()
        rec_qs = rec_qs.filter(
            Q(order__store=store)
            | (
                Q(order__isnull=True)
                & (Q(customer_id__in=store_cust_ids) | ~Q(customer_id__in=other_store_cust_ids))
            )
        )

    for r in rec_qs.order_by('id').iterator(chunk_size=250):
        amt = _q2(r.amount)
        if amt <= 0:
            continue
        desc_u = str(r.description or '').upper()
        is_digital = any(k in desc_u for k in ('UPI', 'BANK', 'CARD', 'NEFT', 'IMPS', 'CHEQUE', 'ONLINE', 'RAZORPAY'))
        dr_acc = coa['1010'] if is_digital else coa['1000']
        post_journal(
            tenant=tenant,
            store=store,
            entry_date=_local_date_of(r.created_at),
            reference_type='PAY_LATER_RECOVERY',
            reference_id=str(r.id),
            description=f"Pay Later Recovery: {r.description or 'Customer Payment'}",
            lines=[
                {'account': dr_acc, 'debit': amt, 'credit': 0, 'narration': 'UPI/Bank' if is_digital else 'Cash'},
                {'account': coa['1100'], 'debit': 0, 'credit': amt, 'narration': 'Pay Later Settled'},
            ],
            created_by=user,
        )
        created['recoveries'] += 1

    # 9. Distributor Invoices (Dr 1200 Inventory Asset, Cr 2000 Accounts Payable) & Payments (Dr 2000, Cr Cash/Safe/Bank)
    posted_dinv = _posted_id_set('DIST_INVOICE')
    posted_dpay = _posted_id_set('DIST_PAYMENT')
    dinv_qs = DistributorInvoice.objects.select_related('vendor')
    if store is not None:
        dinv_qs = dinv_qs.filter(store=store)
    else:
        dinv_qs = dinv_qs.filter(store__tenant=tenant)

    for inv in dinv_qs.order_by('id').iterator(chunk_size=250):
        tot = _q2(inv.total_amount)
        if inv.id not in posted_dinv and tot > 0:
            v_name = inv.vendor.name if inv.vendor_id else 'Supplier'
            post_journal(
                tenant=tenant,
                store=store,
                entry_date=inv.invoice_date or _local_date_of(inv.created_at),
                reference_type='DIST_INVOICE',
                reference_id=str(inv.id),
                description=f"Purchase Bill {inv.invoice_number} ({v_name})",
                lines=[
                    {'account': coa['1200'], 'debit': tot, 'credit': 0, 'narration': f"GRN {inv.invoice_number}"},
                    {'account': coa['2000'], 'debit': 0, 'credit': tot, 'narration': v_name},
                ],
                created_by=user,
            )
            created['distributor_invoices'] += 1

        paid = _q2(inv.paid_amount)
        if inv.id not in posted_dpay and paid > 0:
            v_name = inv.vendor.name if inv.vendor_id else 'Supplier'
            pmode = str(getattr(inv, 'payment_method', 'BANK_TRANSFER') or 'BANK_TRANSFER').upper()
            cr_acc = _payment_method_account(coa, pmode)
            post_journal(
                tenant=tenant,
                store=store,
                entry_date=_local_date_of(inv.paid_at) if inv.paid_at else (inv.invoice_date or timezone.localdate()),
                reference_type='DIST_PAYMENT',
                reference_id=str(inv.id),
                description=f"Supplier Payment {inv.invoice_number} ({v_name})",
                lines=[
                    {'account': coa['2000'], 'debit': paid, 'credit': 0, 'narration': v_name},
                    {'account': cr_acc, 'debit': 0, 'credit': paid, 'narration': pmode},
                ],
                created_by=user,
            )
            created['distributor_payments'] += 1

    # 10. Consignment Vendor Settlements -> Dr 2000 AP (or 5100), Cr Cash/Bank
    posted_vs = _posted_id_set('VENDOR_SETTLEMENT')
    vs_qs = VendorSettlement.objects.filter(status='SETTLED', paid_amount__gt=0).exclude(id__in=posted_vs).select_related('vendor')
    if store is not None:
        vs_qs = vs_qs.filter(store=store)
    else:
        vs_qs = vs_qs.filter(Q(store__tenant=tenant) | Q(store__isnull=True, vendor__tenant=tenant))

    for vs in vs_qs.order_by('id').iterator(chunk_size=250):
        amt = _q2(vs.paid_amount)
        if amt <= 0:
            continue
        pmode = str(getattr(vs, 'payment_method', 'BANK_TRANSFER') or 'BANK_TRANSFER').upper()
        cr_acc = _payment_method_account(coa, pmode)
        v_name = vs.vendor.name if vs.vendor_id else 'Partner'
        post_journal(
            tenant=tenant,
            store=store,
            entry_date=_local_date_of(vs.settled_at or vs.created_at),
            reference_type='VENDOR_SETTLEMENT',
            reference_id=str(vs.id),
            description=f"Consignment Payout {vs.settlement_number} ({v_name})",
            lines=[
                {'account': coa['2000'], 'debit': amt, 'credit': 0, 'narration': v_name},
                {'account': cr_acc, 'debit': 0, 'credit': amt, 'narration': pmode},
            ],
            created_by=user,
        )
        created['vendor_settlements'] += 1

    # 11. Closed POS Shift Cash Over/Short Variances -> Dr 5400 / Cr 1000 (shortage) or Dr 1000 / Cr 5400 (overage)
    posted_sv = _posted_id_set('SHIFT_VARIANCE')
    sh_qs = POSShift.objects.filter(
        status='CLOSED', actual_closing_cash__isnull=False, expected_closing_cash__isnull=False
    ).exclude(id__in=posted_sv)
    if store is not None:
        sh_qs = sh_qs.filter(store=store)
    else:
        sh_qs = sh_qs.filter(store__tenant=tenant)

    for sh in sh_qs.order_by('id').iterator(chunk_size=250):
        var = _q2(sh.actual_closing_cash) - _q2(sh.expected_closing_cash)
        if var == Decimal('0.00'):
            continue
        abs_var = abs(var)
        if var < Decimal('0.00'):
            # Cash shortage: Dr 5400 Cash Over/Short, Cr 1000 POS Cash Drawer
            lines = [
                {'account': coa['5400'], 'debit': abs_var, 'credit': 0, 'narration': f"Shift #{sh.id} Shortage"},
                {'account': coa['1000'], 'debit': 0, 'credit': abs_var, 'narration': f"Shift #{sh.id} Drawer"},
            ]
        else:
            # Cash overage: Dr 1000 POS Cash Drawer, Cr 5400 Cash Over/Short
            lines = [
                {'account': coa['1000'], 'debit': abs_var, 'credit': 0, 'narration': f"Shift #{sh.id} Overage"},
                {'account': coa['5400'], 'debit': 0, 'credit': abs_var, 'narration': f"Shift #{sh.id} Drawer"},
            ]
        post_journal(
            tenant=tenant,
            store=store,
            entry_date=_local_date_of(sh.closing_time or sh.opening_time),
            reference_type='SHIFT_VARIANCE',
            reference_id=str(sh.id),
            description=f"Shift #{sh.id} Cash {'Shortage' if var < 0 else 'Overage'} ({sh.counter_name or 'Counter 1'})",
            lines=lines,
            created_by=user,
        )
        created['shift_variances'] += 1

    return created


def compute_trial_balance(tenant, store=None, *, from_date=None, to_date=None) -> dict:
    ensure_default_coa(tenant, store)
    # Include all active accounts PLUS any inactive account that has posted journal lines (so TB never unbalances)
    line_qs = JournalLine.objects.filter(
        journal__tenant=tenant, journal__store=store, journal__is_posted=True
    )
    if from_date:
        line_qs = line_qs.filter(journal__entry_date__gte=from_date)
    if to_date:
        line_qs = line_qs.filter(journal__entry_date__lte=to_date)

    agg_rows = line_qs.values('account_id').annotate(dr=Sum('debit'), cr=Sum('credit'))
    totals_by_acc = {r['account_id']: (r['dr'], r['cr']) for r in agg_rows}

    accounts = list(
        Account.objects.filter(tenant=tenant, store=store)
        .filter(Q(is_active=True) | Q(id__in=list(totals_by_acc.keys())))
        .order_by('code')
    )

    # Opening balances apply to full/cumulative view (when from_date is not restricting to a sub-period)
    include_opening = not bool(from_date)

    rows = []
    tot_dr = Decimal('0.00')
    tot_cr = Decimal('0.00')
    for acc in accounts:
        raw_dr, raw_cr = totals_by_acc.get(acc.id, (None, None))
        dr = _q2(raw_dr)
        cr = _q2(raw_cr)
        opening = _q2(acc.opening_balance) if include_opening else Decimal('0.00')
        # Debit-normal accounts: ASSET, EXPENSE, 3100 Drawings, 4100 Sales Returns (contra-revenue)
        is_debit_normal = acc.account_type in ('ASSET', 'EXPENSE') or acc.code in ('3100', '4100')
        if is_debit_normal:
            net = opening + dr - cr
            bal_dr = net if net >= 0 else Decimal('0.00')
            bal_cr = -net if net < 0 else Decimal('0.00')
        else:
            net = opening + cr - dr
            bal_cr = net if net >= 0 else Decimal('0.00')
            bal_dr = -net if net < 0 else Decimal('0.00')
        tot_dr += bal_dr
        tot_cr += bal_cr
        rows.append({
            'id': acc.id,
            'code': acc.code,
            'name': acc.name,
            'account_type': acc.account_type,
            'total_debit': float(dr),
            'total_credit': float(cr),
            'balance_debit': float(bal_dr),
            'balance_credit': float(bal_cr),
            'net_balance': float(net),
        })
    return {
        'from_date': from_date.isoformat() if from_date else None,
        'to_date': to_date.isoformat() if to_date else None,
        'accounts': rows,
        'total_debit': float(tot_dr),
        'total_credit': float(tot_cr),
        'is_balanced': tot_dr == tot_cr,
    }


def compute_financial_statements(tenant, store=None, *, from_date=None, to_date=None) -> dict:
    # P&L uses the requested period (from_date..to_date); Balance Sheet is cumulative up to to_date!
    pl_tb = compute_trial_balance(tenant, store, from_date=from_date, to_date=to_date)
    bs_tb = compute_trial_balance(tenant, store, from_date=None, to_date=to_date) if from_date else pl_tb

    rev_rows, exp_rows = [], []
    tot_rev = tot_exp = Decimal('0.00')
    for r in pl_tb['accounts']:
        t = r['account_type']
        net = _q2(r['net_balance'])
        if t == 'REVENUE':
            # 4100 Sales Returns is contra-revenue (reduces net revenue)
            val = -net if r['code'] == '4100' else net
            rev_rows.append({'code': r['code'], 'name': r['name'], 'amount': float(val)})
            tot_rev += val
        elif t == 'EXPENSE':
            exp_rows.append({'code': r['code'], 'name': r['name'], 'amount': float(net)})
            tot_exp += net

    net_profit = tot_rev - tot_exp

    asset_rows, liab_rows, eq_rows = [], [], []
    tot_asset = tot_liab = tot_eq = Decimal('0.00')
    cum_rev = cum_exp = Decimal('0.00')
    for r in bs_tb['accounts']:
        t = r['account_type']
        net = _q2(r['net_balance'])
        if t == 'ASSET':
            asset_rows.append({'code': r['code'], 'name': r['name'], 'amount': float(net)})
            tot_asset += net
        elif t == 'LIABILITY':
            liab_rows.append({'code': r['code'], 'name': r['name'], 'amount': float(net)})
            tot_liab += net
        elif t == 'EQUITY':
            eq_val = -net if r['code'] == '3100' else net
            eq_rows.append({'code': r['code'], 'name': r['name'], 'amount': float(eq_val)})
            tot_eq += eq_val
        elif t == 'REVENUE':
            cum_rev += (-net if r['code'] == '4100' else net)
        elif t == 'EXPENSE':
            cum_exp += net

    retained_profit = cum_rev - cum_exp
    return {
        'from_date': from_date.isoformat() if from_date else None,
        'to_date': to_date.isoformat() if to_date else None,
        'profit_loss': {
            'revenue': rev_rows,
            'expenses': exp_rows,
            'total_revenue': float(tot_rev),
            'total_expenses': float(tot_exp),
            'net_profit': float(net_profit),
        },
        'balance_sheet': {
            'assets': asset_rows,
            'liabilities': liab_rows,
            'equity': eq_rows + [{'code': 'RE', 'name': 'Retained / Current Period Net Profit', 'amount': float(retained_profit)}],
            'total_assets': float(tot_asset),
            'total_liabilities': float(tot_liab),
            'total_equity': float(tot_eq + retained_profit),
            'is_balanced': tot_asset == (tot_liab + tot_eq + retained_profit),
        },
        'trial_balance': pl_tb,
    }
