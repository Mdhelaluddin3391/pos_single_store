"""Double-Entry Accounting services: Default COA, balanced posting, operational sync & reports."""
from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import Account, JournalEntry, JournalLine

DEFAULT_COA = [
    ('1000', 'POS Cash Drawer', 'ASSET', True),
    ('1005', 'Store Safe / Cash Locker', 'ASSET', True),
    ('1010', 'Bank / UPI Account', 'ASSET', True),
    ('1100', 'Accounts Receivable (Pay Later)', 'ASSET', True),
    ('1200', 'Inventory Asset', 'ASSET', True),
    ('2000', 'Accounts Payable (Vendors)', 'LIABILITY', True),
    ('2100', 'GST Output Payable (CGST)', 'LIABILITY', True),
    ('2110', 'GST Output Payable (SGST)', 'LIABILITY', True),
    ('3000', 'Owner Capital', 'EQUITY', True),
    ('3100', 'Owner Drawings', 'EQUITY', True),
    ('4000', 'Sales Revenue', 'REVENUE', True),
    ('4100', 'Sales Returns & Allowances', 'REVENUE', True),
    ('4200', 'Other Income / Carry Bag', 'REVENUE', True),
    ('5000', 'Cost of Goods Sold (COGS)', 'EXPENSE', True),
    ('5100', 'Store Operating Expenses', 'EXPENSE', True),
    ('5200', 'Staff Salaries & Payroll', 'EXPENSE', True),
    ('5300', 'Damaged / Expired Stock Loss', 'EXPENSE', True),
]


def _q2(val) -> Decimal:
    try:
        return Decimal(str(val or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal('0.00')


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
    cnt = JournalEntry.objects.filter(tenant=tenant, entry_number__startswith=prefix).count() + 1
    return f"{prefix}-{cnt:04d}"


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


def _already_posted(tenant, store, ref_type: str, ref_id: str) -> bool:
    return JournalEntry.objects.filter(
        tenant=tenant,
        store=store,
        reference_type=ref_type,
        reference_id=str(ref_id),
    ).exists()


@transaction.atomic
def sync_operations_to_ledger(tenant, store=None, user=None) -> dict:
    """Idempotently post POS Orders, Store Expenses, Cash↔Bank Transfers & Payroll into Double-Entry Books."""
    from orders.models import Order, OrderPayment, PayLaterLedger
    from orders.gst_utils import compute_order_gst_breakdown
    from core.models import StoreExpense, CashBankTransfer, StaffPayrollEntry

    coa = ensure_default_coa(tenant, store)
    created = {'orders': 0, 'expenses': 0, 'transfers': 0, 'payroll': 0, 'recoveries': 0}

    def _posted_id_set(ref_type: str) -> set[int]:
        raw = JournalEntry.objects.filter(
            tenant=tenant, store=store, reference_type=ref_type
        ).values_list('reference_id', flat=True)
        return {int(x) for x in raw if str(x).isdigit()}

    # 1. POS Orders -> Dr Cash/Bank/Receivable, Cr Sales Revenue + Carry Bag + CGST + SGST (and COGS / Inventory)
    posted_orders = _posted_id_set('ORDER')
    orders_qs = Order.objects.filter(status__in=['COMPLETED', 'DELIVERED', 'PAID']).exclude(id__in=posted_orders).prefetch_related('items', 'payments')
    if store is not None:
        orders_qs = orders_qs.filter(store=store)
    for o in orders_qs.order_by('id')[:1000]:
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
                acc = coa['1000'] if pm == 'CASH' else (coa['1100'] if pm == 'PAY_LATER' else coa['1010'])
                lines.append({'account': acc, 'debit': amt, 'credit': 0, 'narration': pm})
            if rem > Decimal('0.00'):
                lines.append({'account': coa['1000'], 'debit': rem, 'credit': 0, 'narration': 'Rounding/Balance'})
        else:
            pm = str(o.payment_method or 'CASH').upper()
            acc = coa['1000'] if pm == 'CASH' else (coa['1100'] if pm == 'PAY_LATER' else coa['1010'])
            lines.append({'account': acc, 'debit': total, 'credit': 0, 'narration': pm})

        if sales_net > 0:
            lines.append({'account': coa['4000'], 'debit': 0, 'credit': sales_net, 'narration': o.invoice_number or o.order_id})
        if carry_fee > 0:
            lines.append({'account': coa['4200'], 'debit': 0, 'credit': carry_fee, 'narration': 'Carry Bag / Handling'})
        if cgst > 0:
            lines.append({'account': coa['2100'], 'debit': 0, 'credit': cgst, 'narration': 'CGST Output'})
        if sgst > 0:
            lines.append({'account': coa['2110'], 'debit': 0, 'credit': sgst, 'narration': 'SGST Output'})

        # Wire COGS (5000) / Inventory Asset (1200) from frozen OrderItem cost snapshots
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
            entry_date=o.created_at.date() if o.created_at else timezone.localdate(),
            reference_type='ORDER',
            reference_id=str(o.id),
            description=f"Sale {o.invoice_number or o.order_id}",
            lines=lines,
            created_by=user,
        )
        created['orders'] += 1

    # 2. Store Expenses -> Dr Expense, Cr Drawer (1000), Store Safe (1005), or Bank/UPI (1010)
    # Exclude payroll-linked StoreExpense rows so salaries are NEVER double-counted!
    payroll_linked_exp_ids = set(
        StaffPayrollEntry.objects.filter(linked_expense__isnull=False).values_list('linked_expense_id', flat=True)
    )
    posted_exps = _posted_id_set('EXPENSE')
    exp_qs = StoreExpense.objects.exclude(id__in=posted_exps).exclude(id__in=payroll_linked_exp_ids)
    if store is not None:
        exp_qs = exp_qs.filter(store=store)
    for e in exp_qs.order_by('id')[:1000]:
        pay_status = str(getattr(e, 'payment_status', 'PAID') or 'PAID').upper()
        if pay_status == 'PENDING':
            continue
        raw_amt = getattr(e, 'paid_amount', None) if pay_status == 'PARTIAL' else e.amount
        amt = _q2(raw_amt if raw_amt is not None else e.amount)
        if amt <= 0:
            continue
        pmode = str(getattr(e, 'payment_mode', 'CASH_DRAWER') or 'CASH_DRAWER').upper()
        if pmode == 'CASH_DRAWER':
            cr_acc = coa['1000']
        elif pmode in ('STORE_SAFE', 'PETTY_CASH'):
            cr_acc = coa['1005']
        else:
            cr_acc = coa['1010']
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

    # 3. 3-Tier Treasury Transfers: Drawer (1000) <-> Store Safe (1005) <-> Bank (1010) / Drawings / Capital
    posted_txs = _posted_id_set('TRANSFER')
    tx_qs = CashBankTransfer.objects.exclude(id__in=posted_txs)
    if store is not None:
        tx_qs = tx_qs.filter(store=store)
    for t in tx_qs.order_by('id')[:1000]:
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

    # 4. Staff Payroll -> Dr Salaries (5200), Cr Drawer/Safe/Bank
    posted_pr = _posted_id_set('PAYROLL')
    pr_qs = StaffPayrollEntry.objects.exclude(id__in=posted_pr)
    if store is not None:
        pr_qs = pr_qs.filter(store=store)
    for p in pr_qs.order_by('id')[:1000]:
        amt = _q2(p.paid_amount)
        if amt <= 0:
            continue
        pmode = str(getattr(p, 'payment_mode', 'CASH_DRAWER') or 'CASH_DRAWER').upper()
        cr_acc = coa['1000'] if pmode == 'CASH_DRAWER' else (coa['1005'] if pmode in ('STORE_SAFE', 'PETTY_CASH') else coa['1010'])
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

    # 5. Customer Pay Later Recoveries (CREDIT entries, EXCLUDING Return/Refund credits!) -> Dr Cash/Bank, Cr AR (1100)
    posted_rec = _posted_id_set('PAY_LATER_RECOVERY')
    rec_qs = (
        PayLaterLedger.objects.filter(type='CREDIT', customer__tenant=tenant)
        .exclude(id__in=posted_rec)
        .exclude(description__istartswith='Return/Refund')
        .exclude(description__icontains='Reversed')
    )
    for r in rec_qs.order_by('id')[:1000]:
        amt = _q2(r.amount)
        if amt <= 0:
            continue
        desc_u = str(r.description or '').upper()
        is_digital = any(k in desc_u for k in ('UPI', 'BANK', 'CARD', 'NEFT', 'IMPS', 'CHEQUE', 'ONLINE', 'RAZORPAY'))
        dr_acc = coa['1010'] if is_digital else coa['1000']
        post_journal(
            tenant=tenant,
            store=store,
            entry_date=r.created_at.date() if r.created_at else timezone.localdate(),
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

    return created


def compute_trial_balance(tenant, store=None) -> dict:
    ensure_default_coa(tenant, store)
    accounts = list(Account.objects.filter(tenant=tenant, store=store, is_active=True).order_by('code'))
    # Single grouped SQL aggregate across all accounts (zero N+1!)
    agg_rows = (
        JournalLine.objects.filter(
            journal__tenant=tenant, journal__store=store, journal__is_posted=True
        )
        .values('account_id')
        .annotate(dr=Sum('debit'), cr=Sum('credit'))
    )
    totals_by_acc = {r['account_id']: (r['dr'], r['cr']) for r in agg_rows}

    rows = []
    tot_dr = Decimal('0.00')
    tot_cr = Decimal('0.00')
    for acc in accounts:
        raw_dr, raw_cr = totals_by_acc.get(acc.id, (None, None))
        dr = _q2(raw_dr)
        cr = _q2(raw_cr)
        opening = _q2(acc.opening_balance)
        # Debit-normal accounts: ASSET, EXPENSE, 3100 Drawings
        is_debit_normal = acc.account_type in ('ASSET', 'EXPENSE') or acc.code == '3100'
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
        'accounts': rows,
        'total_debit': float(tot_dr),
        'total_credit': float(tot_cr),
        'is_balanced': tot_dr == tot_cr,
    }


def compute_financial_statements(tenant, store=None) -> dict:
    tb = compute_trial_balance(tenant, store)
    rev_rows, exp_rows, asset_rows, liab_rows, eq_rows = [], [], [], [], []
    tot_rev = tot_exp = tot_asset = tot_liab = tot_eq = Decimal('0.00')

    for r in tb['accounts']:
        t = r['account_type']
        net = _q2(r['net_balance'])
        item = {'code': r['code'], 'name': r['name'], 'amount': float(net)}
        if t == 'REVENUE':
            rev_rows.append(item)
            tot_rev += net
        elif t == 'EXPENSE':
            exp_rows.append(item)
            tot_exp += net
        elif t == 'ASSET':
            asset_rows.append(item)
            tot_asset += net
        elif t == 'LIABILITY':
            liab_rows.append(item)
            tot_liab += net
        elif t == 'EQUITY':
            # Drawings (3100) reduces equity
            eq_val = -net if r['code'] == '3100' else net
            eq_rows.append({'code': r['code'], 'name': r['name'], 'amount': float(eq_val)})
            tot_eq += eq_val

    net_profit = tot_rev - tot_exp
    return {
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
            'equity': eq_rows + [{'code': 'RE', 'name': 'Current Period Net Profit / (Loss)', 'amount': float(net_profit)}],
            'total_assets': float(tot_asset),
            'total_liabilities': float(tot_liab),
            'total_equity': float(tot_eq + net_profit),
            'is_balanced': tot_asset == (tot_liab + tot_eq + net_profit),
        },
        'trial_balance': tb,
    }
