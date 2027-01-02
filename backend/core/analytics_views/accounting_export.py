import csv
from datetime import datetime
from decimal import Decimal
import io
import logging

from django.db.models import Sum, F, Count, Value, DecimalField, Case, When, Q
from django.http import HttpResponse
from rest_framework import status
from rest_framework.response import Response

from core.models import StoreExpense, InboundTransportExpense
from core.utils.security import sanitize_csv_row
from inventory.models import Inventory, InboundLog
from orders.models import OrderPayment, POSShift
from warehouse.models import Store

logger = logging.getLogger(__name__)

from .base import AnalyticsBaseAPIView
from .sales import (
    AnalyticsBrandsView,
    AnalyticsCategoriesView,
    AnalyticsDiscountsView,
    AnalyticsOverviewView,
    AnalyticsSKUsView,
)


class AnalyticsVendorsView(AnalyticsBaseAPIView):
    """
    Vendor Performance, Sell-Through Rate (STR) & Supply Intelligence.
    Returns:
    - Vendor name, Phone, Inward units supplied
    - Units sold in period
    - Sell-Through Rate (STR %)
    - Gross sales turnover created by vendor
    - Platform commission earned
    - Net payable to vendor (Settled vs Pending)
    - Recommended Replenishment Quantity based on 7-day velocity
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)
        vendor_items = self.get_delivered_items(delivered_orders).filter(vendor__vendor_type='CONSIGNMENT_PARTNER')

        # Days for velocity
        if start_date and end_date:
            days_count = max(1, (end_date.date() - start_date.date()).days + 1)
        else:
            days_count = 1

        # Sales aggregation per vendor
        vendor_sales_agg = (
            vendor_items.values(
                'vendor_id',
                'vendor__name',
                'vendor__phone',
                'vendor__default_commission_percentage'
            )
            .annotate(
                units_sold=Sum('quantity'),
                gross_sales=Sum(F('quantity') * F('price'), output_field=DecimalField()),
                commission_earned=Sum('commission_amount'),
                net_payout=Sum('vendor_payout'),
                pending_payout=Sum(
                    Case(When(is_vendor_settled=False, then='vendor_payout'), default=Value(0), output_field=DecimalField())
                ),
                settled_payout=Sum(
                    Case(When(is_vendor_settled=True, then='vendor_payout'), default=Value(0), output_field=DecimalField())
                ),
                unique_products=Count('product_id', distinct=True)
            )
            .order_by('-gross_sales')
        )

        # Inward receipts aggregation
        inward_qs = InboundLog.objects.all()
        if store_id:
            inward_qs = inward_qs.filter(store_id=store_id)
        if start_date:
            inward_qs = inward_qs.filter(timestamp__gte=start_date)
        if end_date:
            inward_qs = inward_qs.filter(timestamp__lte=end_date)

        inward_map = {
            row['vendor_id']: float(row['inward_units'] or 0.0)
            for row in inward_qs.values('vendor_id').annotate(inward_units=Sum('quantity'))
        }

        vendors_list = []
        for v in vendor_sales_agg:
            vid = v['vendor_id']
            v_name = v['vendor__name'] or f"Vendor #{vid}"
            phone = v['vendor__phone'] or ''
            units_sold = int(v['units_sold'] or 0)
            gross_sales = float(v['gross_sales'] or Decimal('0.00'))
            commission = float(v['commission_earned'] or Decimal('0.00'))
            net_payout = float(v['net_payout'] or Decimal('0.00'))
            pending = float(v['pending_payout'] or Decimal('0.00'))
            settled = float(v['settled_payout'] or Decimal('0.00'))
            
            inward_units = inward_map.get(vid, 0.0)
            # Sell-through rate
            str_pct = round((units_sold / inward_units * 100), 2) if inward_units > 0 else 100.0 if units_sold > 0 else 0.0
            
            # Forecast recommended batch for next 7 days
            daily_burn = units_sold / days_count
            suggested_7d_replenishment = max(10, int(round(daily_burn * 7 * 1.15))) # 15% safety buffer

            vendors_list.append({
                'vendor_id': vid,
                'vendor_name': v_name,
                'phone': phone,
                'commission_rate_pct': float(v['vendor__default_commission_percentage'] or 0.0),
                'inward_units_received': inward_units,
                'units_sold': units_sold,
                'sell_through_rate_pct': str_pct,
                'gross_sales': gross_sales,
                'platform_commission': commission,
                'net_payout': net_payout,
                'pending_payout': pending,
                'settled_payout': settled,
                'products_count': v['unique_products'],
                'suggested_next_batch_units': suggested_7d_replenishment,
            })

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'total_vendors': len(vendors_list),
            'vendors': vendors_list,
        }, status=status.HTTP_200_OK)


class AnalyticsAccountingView(AnalyticsBaseAPIView):
    """
    Penny-Accurate Accounting & Reconciliation Ledger.
    Returns:
    - Realized Cash in Hand vs Bank / UPI vs Pay Later (Accounts Receivable)
    - Accounts Payable to Vendors
    - Current Total Inventory Asset Valuation at Cost Price
    - Categorized Operating Expenses (Rent, Staff, Transport, Utilities)
    - GST Output Tax Liability breakdown (CGST + SGST collected)
    - Latest Active POS Shift Till Drawer balance & variance
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)
        
        # Payment bifurcation
        payments_agg = (
            OrderPayment.objects.filter(order__in=delivered_orders)
            .values('payment_method')
            .annotate(total=Sum('amount'))
        )
        pay_map = {p['payment_method']: float(p['total'] or 0.0) for p in payments_agg}
        
        cash_sales = pay_map.get('CASH', 0.0) + pay_map.get('COD', 0.0)
        upi_sales = pay_map.get('UPI', 0.0)
        card_sales = pay_map.get('CARD', 0.0)
        online_sales = (
            pay_map.get('ONLINE', 0.0)
            + pay_map.get('RAZORPAY', 0.0)
            + pay_map.get('NET_BANKING', 0.0)
            + pay_map.get('BANK_TRANSFER', 0.0)
            + pay_map.get('CHEQUE', 0.0)
            + pay_map.get('GIFT_CARD', 0.0)
        )
        wallet_sales = pay_map.get('WALLET', 0.0)
        pay_later_sales = pay_map.get('PAY_LATER', 0.0) + pay_map.get('STORE_CREDIT', 0.0)

        # Fallback for delivered orders recorded without granular OrderPayment rows
        paid_order_ids = set(
            OrderPayment.objects.filter(order__in=delivered_orders).values_list('order_id', flat=True).distinct()
        )
        for o in delivered_orders.exclude(id__in=paid_order_ids).only('payment_method', 'total_amount'):
            pm = (o.payment_method or '').upper()
            amt = float(o.total_amount or 0.0)
            if pm in ('CASH', 'COD'):
                cash_sales += amt
            elif pm == 'UPI':
                upi_sales += amt
            elif pm == 'CARD':
                card_sales += amt
            elif pm in ('ONLINE', 'RAZORPAY', 'NET_BANKING', 'NETBANKING', 'BANK_TRANSFER', 'NEFT', 'IMPS', 'RTGS', 'CHEQUE', 'GIFT_CARD'):
                online_sales += amt
            elif pm == 'WALLET':
                wallet_sales += amt
            elif pm in ('PAY_LATER', 'STORE_CREDIT'):
                pay_later_sales += amt

        total_realized_cash = cash_sales
        total_bank_inflows = upi_sales + card_sales + online_sales

        # Operating Expenses Breakdown (channel-weighted when ONLINE or POS is requested)
        from core.accounting_services.passbook import allocate_amount_for_channel
        expenses_q = StoreExpense.objects.filter(payment_status='PAID').select_related('category')
        transport_q = InboundTransportExpense.objects.all()
        if store_id:
            expenses_q = expenses_q.filter(Q(store_id=store_id) | Q(store__isnull=True))
            transport_q = transport_q.filter(store_id=store_id)
        if start_date:
            s_d = start_date.date() if hasattr(start_date, 'date') else start_date
            expenses_q = expenses_q.filter(expense_date__gte=s_d)
            transport_q = transport_q.filter(trip_date__gte=s_d)
        if end_date:
            e_d = end_date.date() if hasattr(end_date, 'date') else end_date
            expenses_q = expenses_q.filter(expense_date__lte=e_d)
            transport_q = transport_q.filter(trip_date__lte=e_d)

        book_ch = 'CONSOLIDATED' if channel not in ('ONLINE', 'POS') else channel
        cat_totals = {}
        for exp in expenses_q:
            alloc = allocate_amount_for_channel(exp.paid_amount or exp.amount, exp, book_ch)
            if alloc <= Decimal('0.00'):
                continue
            cname = exp.category.name if exp.category_id else 'General OpEx'
            cat_totals[cname] = cat_totals.get(cname, Decimal('0.00')) + alloc
        expense_breakdown = [
            {'category': k, 'amount': float(v)}
            for k, v in sorted(cat_totals.items(), key=lambda x: -x[1])
        ]
        if channel != 'POS':
            transport_total = float(transport_q.aggregate(t=Sum('amount'))['t'] or Decimal('0.00'))
            if transport_total > 0:
                expense_breakdown.append({'category': 'Inbound Transport Freight', 'amount': transport_total})

        total_expenses = sum(item['amount'] for item in expense_breakdown)

        # Inventory Asset Valuation split cleanly:
        # Store-Owned Asset (Direct + Company Distributor Purchased) vs Consignment Partner Stock Held (Memo)
        inv_q = (
            Inventory.objects.filter(on_hand__gt=F('quarantined'))
            .exclude(bin__shelf__rack__zone__code__iexact='DMG')
            .select_related('vendor', 'batch', 'batch__vendor', 'product')
        )
        if store_id:
            inv_q = inv_q.filter(store_id=store_id)

        store_owned_inventory_val = 0.0
        distributor_owned_inventory_val = 0.0
        consignment_partner_stock_val = 0.0
        for inv in inv_q:
            on_h = float(inv.on_hand or 0.0)
            quar = float(inv.quarantined or 0.0)
            stock = max(0.0, on_h - quar)
            cost = float(inv.batch.purchase_price or 0.0) if inv.batch_id else 0.0
            if cost <= 0:
                cost = float(inv.product.mrp or 0.0) * 0.75
            val = stock * cost
            v_obj = inv.vendor if inv.vendor_id else (inv.batch.vendor if (inv.batch_id and inv.batch.vendor_id) else None)
            if v_obj and getattr(v_obj, 'vendor_type', '') == 'CONSIGNMENT_PARTNER':
                consignment_partner_stock_val += val
            elif v_obj:
                store_owned_inventory_val += val
                distributor_owned_inventory_val += val
            else:
                store_owned_inventory_val += val

        from pos.models import PosItem
        pos_inv_q = PosItem.objects.filter(is_active=True, stock_quantity__gt=0, linked_online_product__isnull=True).select_related('vendor')
        if store_id:
            pos_inv_q = pos_inv_q.filter(store_id=store_id)
        for pi in pos_inv_q:
            p_qty = float(pi.stock_quantity or 0.0)
            p_cost = float(pi.purchase_cost or 0.0)
            if p_cost <= 0:
                p_cost = float(pi.selling_price or pi.mrp or 0.0) * 0.75
            val = p_qty * p_cost
            if pi.vendor_id and getattr(pi.vendor, 'vendor_type', '') == 'CONSIGNMENT_PARTNER':
                consignment_partner_stock_val += val
            elif pi.vendor_id:
                store_owned_inventory_val += val
                distributor_owned_inventory_val += val
            else:
                store_owned_inventory_val += val

        total_inventory_asset_valuation = round(store_owned_inventory_val, 2)
        distributor_owned_inventory_val = round(distributor_owned_inventory_val, 2)
        consignment_partner_stock_val = round(consignment_partner_stock_val, 2)

        # Accounts Payable to Vendors: BOTH Commission Partner Unsettled Payouts AND Unpaid Distributor Invoices
        delivered_items = self.get_delivered_items(delivered_orders)
        consignment_partner_payables = round(float(
            delivered_items.filter(vendor__vendor_type='CONSIGNMENT_PARTNER', is_vendor_settled=False)
            .aggregate(t=Sum('vendor_payout'))['t'] or Decimal('0.00')
        ), 2)
        from vendors.models import DistributorInvoice
        dinv_qs = DistributorInvoice.objects.exclude(status='PAID')
        if store_id:
            dinv_qs = dinv_qs.filter(store_id=store_id)
        distributor_invoices_payable = round(float(
            sum(
                max(Decimal('0.00'), (di.total_amount or Decimal('0.00')) - (di.paid_amount or Decimal('0.00')))
                for di in dinv_qs.only('total_amount', 'paid_amount')
            )
        ), 2)
        unsettled_vendor_payables = round(consignment_partner_payables + distributor_invoices_payable, 2)

        # Complete Pay Later (Accounts Receivable) Reconciliation: Opening, New Credit, Cash/UPI Recoveries & Live Closing Due
        from orders.models import PayLaterLedger, PosCustomer
        pl_cust_qs = PosCustomer.objects.filter(total_due__gt=0)
        pl_led_qs = PayLaterLedger.objects.all()
        if store_id:
            st_obj = Store.objects.filter(id=store_id).only('id', 'tenant_id').first()
            if st_obj and st_obj.tenant_id:
                other_only = (
                    PayLaterLedger.objects.filter(order__isnull=False)
                    .exclude(order__store_id=store_id)
                    .values_list('customer_id', flat=True).distinct()
                )
                this_st = (
                    PayLaterLedger.objects.filter(order__store_id=store_id)
                    .values_list('customer_id', flat=True).distinct()
                )
                pl_cust_qs = pl_cust_qs.filter(tenant_id=st_obj.tenant_id).exclude(Q(id__in=other_only) & ~Q(id__in=this_st))
                pl_led_qs = pl_led_qs.filter(customer__tenant_id=st_obj.tenant_id).exclude(Q(customer_id__in=other_only) & ~Q(customer_id__in=this_st))
        pl_live_closing_due = round(float(pl_cust_qs.aggregate(t=Sum('total_due'))['t'] or Decimal('0.00')), 2)
        pl_due_customers_count = pl_cust_qs.count()

        pl_opening_due = 0.0
        if start_date:
            op_pl = pl_led_qs.filter(created_at__lt=start_date).aggregate(
                deb=Sum(Case(When(type='DEBIT', then='amount'), default=Value(0), output_field=DecimalField())),
                cred=Sum(Case(When(type='CREDIT', then='amount'), default=Value(0), output_field=DecimalField())),
            )
            pl_opening_due = round(max(0.0, float((op_pl['deb'] or 0) - (op_pl['cred'] or 0))), 2)
        per_pl = pl_led_qs
        if start_date:
            per_pl = per_pl.filter(created_at__gte=start_date)
        if end_date:
            per_pl = per_pl.filter(created_at__lte=end_date)
        pl_new_credit_given = round(float(per_pl.filter(type='DEBIT').aggregate(t=Sum('amount'))['t'] or Decimal('0.00')), 2)
        pl_rec_cash = 0.0
        pl_rec_upi_bank = 0.0
        for rec in per_pl.filter(type='CREDIT').only('amount', 'description'):
            amt = float(rec.amount or 0)
            du = str(rec.description or '').upper()
            if any(tok in du for tok in ('UPI', 'CARD', 'BANK', 'NEFT', 'IMPS', 'CHEQUE', 'ONLINE', 'RAZORPAY')):
                pl_rec_upi_bank += amt
            else:
                pl_rec_cash += amt
        pl_rec_cash = round(pl_rec_cash, 2)
        pl_rec_upi_bank = round(pl_rec_upi_bank, 2)
        pl_rec_total = round(pl_rec_cash + pl_rec_upi_bank, 2)

        # Customer Prepaid Wallet Liability (use subqueries to avoid multi-address/order JOIN fanout on Sum)
        from users.models import CustomerWallet, Address
        from orders.models import Order as WalletScopeOrder
        wallet_q = CustomerWallet.objects.all()
        if store_id:
            wallet_q = wallet_q.filter(
                Q(user__store_id=store_id)
                | Q(user__registered_stores__id=store_id)
                | Q(user_id__in=Address.objects.filter(nearest_store_id=store_id).values('user_id'))
                | Q(user_id__in=WalletScopeOrder.objects.filter(store_id=store_id).values('user_id'))
            ).distinct()
        customer_wallet_liability = round(float(wallet_q.aggregate(t=Sum('balance'))['t'] or Decimal('0.00')), 2)

        # Exact GST Output Tax Breakdown via per-order discount-prorated slab engine (no flat /1.05 guessing)
        from orders.gst_utils import compute_order_gst_breakdown
        gross_turnover = float(delivered_orders.aggregate(t=Sum('total_amount'))['t'] or Decimal('0.00'))
        gst_tot = Decimal('0.00')
        cgst_tot = Decimal('0.00')
        sgst_tot = Decimal('0.00')
        taxable_tot = Decimal('0.00')
        for o in delivered_orders.select_related('store').prefetch_related('items__product', 'items__pos_item'):
            bd = compute_order_gst_breakdown(o)
            taxable_tot += Decimal(str(bd.get('total_taxable') or 0))
            gst_tot += Decimal(str(bd.get('total_gst') or 0))
            cgst_tot += Decimal(str(bd.get('total_cgst') or 0))
            sgst_tot += Decimal(str(bd.get('total_sgst') or 0))
        total_gst_collected = round(float(gst_tot), 2)
        taxable_turnover = round(float(taxable_tot), 2) if gst_tot > 0 else gross_turnover
        cgst_collected = round(float(cgst_tot), 2)
        sgst_collected = round(float(sgst_tot), 2)

        # Latest POS Shift Cash Drawer Status
        shift_q = POSShift.objects.all()
        if store_id:
            shift_q = shift_q.filter(store_id=store_id)
        latest_shift = shift_q.order_by('-opening_time').first()

        shift_info = None
        if latest_shift:
            shift_info = {
                'shift_id': latest_shift.id,
                'status': latest_shift.status,
                'cashier': (latest_shift.cashier.name or latest_shift.cashier.phone) if latest_shift.cashier else 'Terminal Cashier',
                'opening_float': float(latest_shift.opening_float or 0.0),
                'opening_time': latest_shift.opening_time.isoformat() if latest_shift.opening_time else None,
                'closing_cash_actual': float(latest_shift.actual_closing_cash) if latest_shift.actual_closing_cash is not None else None,
                'closing_cash_expected': float(latest_shift.expected_closing_cash) if latest_shift.expected_closing_cash is not None else None,
                'variance': float(latest_shift.actual_closing_cash - latest_shift.expected_closing_cash) if latest_shift.actual_closing_cash is not None else None,
            }

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'ledger': {
                'assets': {
                    'cash_in_till': round(total_realized_cash + pl_rec_cash, 2),
                    'cash_from_sales': round(total_realized_cash, 2),
                    'bank_and_upi_in_transit': round(total_bank_inflows + pl_rec_upi_bank, 2),
                    'bank_and_upi_from_sales': round(total_bank_inflows, 2),
                    'accounts_receivable_pay_later': pl_live_closing_due,
                    'pay_later_sales_in_period': round(pay_later_sales, 2),
                    'inventory_asset_valuation_at_cost': total_inventory_asset_valuation,
                    'distributor_purchased_inventory_cost': distributor_owned_inventory_val,
                    'consignment_partner_stock_held_memo': consignment_partner_stock_val,
                },
                'pay_later': {
                    'opening_due': pl_opening_due,
                    'new_credit_given': pl_new_credit_given,
                    'recovered_total': pl_rec_total,
                    'recovered_cash': pl_rec_cash,
                    'recovered_upi_bank': pl_rec_upi_bank,
                    'closing_live_due': pl_live_closing_due,
                    'due_customers_count': pl_due_customers_count,
                },
                'liabilities': {
                    'accounts_payable_to_vendors': unsettled_vendor_payables,
                    'distributor_invoices_payable': distributor_invoices_payable,
                    'consignment_partner_payout_payable': consignment_partner_payables,
                    'customer_wallet_liability': customer_wallet_liability,
                    'gst_output_liability': total_gst_collected,
                    'cgst_payable': cgst_collected,
                    'sgst_payable': sgst_collected,
                },
                'turnover': {
                    'gross_turnover': gross_turnover,
                    'taxable_turnover': taxable_turnover,
                    'total_expenses': total_expenses,
                    'wallet_prepaid_sales': wallet_sales,
                },
            },
            'expense_breakdown': expense_breakdown,
            'latest_pos_shift': shift_info,
        }, status=status.HTTP_200_OK)


class AnalyticsExportView(AnalyticsBaseAPIView):
    """
    1-Click CSV / Audit Export Endpoint for Chartered Accountants (CA) & Store Auditors.
    Supported types:
    - ?type=pnl
    - ?type=brands
    - ?type=categories
    - ?type=skus
    - ?type=vendors
    - ?type=accounting
    """
    def get(self, request):
        export_type = request.query_params.get('type', 'pnl').lower()
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)

        output = io.StringIO()
        output.write('\ufeff')  # UTF-8 BOM for clean Excel opening
        raw_writer = csv.writer(output)

        class _SafeCsvWriter:
            def writerow(self, row):
                raw_writer.writerow(sanitize_csv_row(row))

        writer = _SafeCsvWriter()

        date_suffix = datetime.now().strftime('%Y%m%d_%H%M')

        if export_type == 'brands':
            view = AnalyticsBrandsView()
            view.request = request
            res = view.get(request)
            brands = res.data.get('brands', [])

            writer.writerow(['Brand ID', 'Brand Name', 'Gross Revenue (Rs.)', 'COGS (Rs.)', 'Gross Profit (Rs.)', 'Gross Margin (%)', 'Units Sold', 'Unique SKUs', 'Market Share (%)'])
            for b in brands:
                writer.writerow([
                    b['brand_id'] or 'N/A',
                    b['brand_name'],
                    f"{b['revenue']:.2f}",
                    f"{b['cogs']:.2f}",
                    f"{b['gross_profit']:.2f}",
                    f"{b['gross_margin_pct']:.2f}%",
                    b['units_sold'],
                    b['skus_count'],
                    f"{b['market_share_pct']:.2f}%",
                ])
            filename = f"FinovaPOS_Brands_Report_{date_suffix}.csv"

        elif export_type == 'categories':
            view = AnalyticsCategoriesView()
            view.request = request
            res = view.get(request)
            cats = res.data.get('categories', [])

            writer.writerow(['Category ID', 'Category Name', 'Gross Revenue (Rs.)', 'COGS (Rs.)', 'Gross Profit (Rs.)', 'Gross Margin (%)', 'Units Sold', 'Unique SKUs', 'Share (%)'])
            for c in cats:
                writer.writerow([
                    c['category_id'] or 'N/A',
                    c['category_name'],
                    f"{c['revenue']:.2f}",
                    f"{c['cogs']:.2f}",
                    f"{c['gross_profit']:.2f}",
                    f"{c['gross_margin_pct']:.2f}%",
                    c['units_sold'],
                    c['skus_count'],
                    f"{c['share_pct']:.2f}%",
                ])
            filename = f"FinovaPOS_Categories_Report_{date_suffix}.csv"

        elif export_type == 'skus':
            view = AnalyticsSKUsView()
            view.request = request
            res = view.get(request)
            skus = res.data.get('skus', [])

            writer.writerow(['Product ID', 'Product Name', 'Barcode', 'SKU', 'Category', 'Brand', 'MRP', 'Units Sold', 'Revenue (Rs.)', 'COGS (Rs.)', 'Profit (Rs.)', 'Margin (%)', 'Stock On Hand', 'Daily Velocity', 'DOI (Days)', 'Status'])
            for s in skus:
                writer.writerow([
                    s['product_id'],
                    s['name'],
                    s['barcode'],
                    s['sku'],
                    s['category'],
                    s['brand'],
                    f"{s['mrp']:.2f}",
                    s['units_sold'],
                    f"{s['revenue']:.2f}",
                    f"{s['cogs']:.2f}",
                    f"{s['profit']:.2f}",
                    f"{s['margin_pct']:.2f}%",
                    s['current_stock'],
                    s['daily_velocity'],
                    s['doi_days'],
                    s['status'],
                ])
            filename = f"FinovaPOS_SKU_Economics_{date_suffix}.csv"

        elif export_type == 'vendors':
            view = AnalyticsVendorsView()
            view.request = request
            res = view.get(request)
            vendors = res.data.get('vendors', [])

            writer.writerow(['Vendor ID', 'Vendor Name', 'Phone', 'Commission Rate (%)', 'Inward Units Received', 'Units Sold', 'Sell-Through Rate (%)', 'Gross Sales (Rs.)', 'Platform Commission (Rs.)', 'Net Payable (Rs.)', 'Pending Payout (Rs.)', 'Settled Payout (Rs.)', 'Suggested 7-Day Batch'])
            for v in vendors:
                writer.writerow([
                    v['vendor_id'],
                    v['vendor_name'],
                    v['phone'],
                    f"{v['commission_rate_pct']:.2f}%",
                    v['inward_units_received'],
                    v['units_sold'],
                    f"{v['sell_through_rate_pct']:.2f}%",
                    f"{v['gross_sales']:.2f}",
                    f"{v['platform_commission']:.2f}",
                    f"{v['net_payout']:.2f}",
                    f"{v['pending_payout']:.2f}",
                    f"{v['settled_payout']:.2f}",
                    v['suggested_next_batch_units'],
                ])
            filename = f"FinovaPOS_Vendor_Performance_{date_suffix}.csv"

        elif export_type == 'accounting':
            view = AnalyticsAccountingView()
            view.request = request
            res = view.get(request)
            ledger = res.data.get('ledger', {})

            writer.writerow(['Financial Ledger Account', 'Category', 'Balance / Amount (Rs.)'])
            assets = ledger.get('assets', {})
            for k, val in assets.items():
                writer.writerow([k.replace('_', ' ').title(), 'Current Asset', f"{val:.2f}"])
            liabilities = ledger.get('liabilities', {})
            for k, val in liabilities.items():
                writer.writerow([k.replace('_', ' ').title(), 'Current Liability', f"{val:.2f}"])
            turnover = ledger.get('turnover', {})
            for k, val in turnover.items():
                writer.writerow([k.replace('_', ' ').title(), 'P&L Turnover', f"{val:.2f}"])
            filename = f"FinovaPOS_Accounting_Ledger_{date_suffix}.csv"

        elif export_type == 'discounts':
            view = AnalyticsDiscountsView()
            view.request = request
            res = view.get(request)
            orders = res.data.get('recent_discounted_orders', [])

            writer.writerow(['Order Code', 'Invoice Number', 'Channel', 'Customer Name', 'Customer Phone', 'Cashier', 'Bill Total (Rs.)', 'Total Discount (Rs.)', 'Loyalty Milestone Discount (Rs.)', 'Order Type', 'Date'])
            for o in orders:
                writer.writerow([
                    o['order_id'] or o['id'],
                    o['invoice_number'] or '',
                    o['channel'],
                    o['customer_name'],
                    o['customer_phone'],
                    o['cashier_name'] or '',
                    f"{o['total_amount']:.2f}",
                    f"{o['discount_amount']:.2f}",
                    f"{o['loyalty_discount_amount']:.2f}",
                    o['order_type'],
                    o['created_at'] or '',
                ])
            filename = f"FinovaPOS_Discounts_Loyalty_Report_{date_suffix}.csv"

        elif export_type == 'gst':
            from .reports import AnalyticsGstReportView
            view = AnalyticsGstReportView()
            view.request = request
            res = view.get(request)
            writer.writerow(['HSN Code', 'GST Rate (%)', 'Qty', 'Taxable Value (Rs.)', 'CGST (Rs.)', 'SGST (Rs.)', 'Total GST (Rs.)', 'Gross Sales (Rs.)'])
            for s in res.data.get('hsn_slabs', []):
                writer.writerow([
                    s['hsn_code'], f"{s['gst_rate']:.2f}", s['qty'],
                    f"{s['taxable_value']:.2f}", f"{s['cgst_amount']:.2f}",
                    f"{s['sgst_amount']:.2f}", f"{s['total_gst']:.2f}", f"{s['gross_value']:.2f}",
                ])
            filename = f"FinovaPOS_GST_HSN_Report_{date_suffix}.csv"

        elif export_type == 'customers':
            from .reports import AnalyticsCustomersReportView
            view = AnalyticsCustomersReportView()
            view.request = request
            res = view.get(request)
            writer.writerow(['Customer Name', 'Phone', 'Orders', 'Total Spend (Rs.)', 'Avg Order Value (Rs.)', 'Last Order'])
            for c in res.data.get('top_customers', []):
                writer.writerow([
                    c['name'], c['phone'], c['orders'],
                    f"{c['total_spend']:.2f}", f"{c['aov']:.2f}", c['last_order'],
                ])
            filename = f"FinovaPOS_Customers_Report_{date_suffix}.csv"

        elif export_type == 'inventory':
            from .reports import AnalyticsInventoryHealthView
            view = AnalyticsInventoryHealthView()
            view.request = request
            res = view.get(request)
            writer.writerow(['Report Type', 'Product Name', 'SKU / Batch', 'Date / Expiry', 'On Hand Qty', 'Value (Rs.)'])
            for d in res.data.get('dead_stock', []):
                writer.writerow(['DEAD_STOCK', d['name'], d['sku'], '-', d['on_hand'], f"{d['tied_up_value']:.2f}"])
            for e in res.data.get('expiring_items', []):
                writer.writerow([f"EXPIRY_{e['bucket'].upper()}", e['product_name'], e['batch_number'], e['expiry_date'], e['qty'], f"{e['value']:.2f}"])
            filename = f"FinovaPOS_Inventory_Health_{date_suffix}.csv"

        elif export_type == 'gstr1_b2cs':
            from .reports import AnalyticsGstReportView
            view = AnalyticsGstReportView()
            view.request = request
            res = view.get(request)
            writer.writerow(['GST Rate (%)', 'Taxable Value (Rs.)', 'CGST (Rs.)', 'SGST (Rs.)', 'Total GST (Rs.)', 'Gross Value (Rs.)'])
            for s in res.data.get('b2cs_slabs', []):
                writer.writerow([
                    f"{s['gst_rate']:.2f}", f"{s['taxable_value']:.2f}",
                    f"{s['cgst_amount']:.2f}", f"{s['sgst_amount']:.2f}",
                    f"{s['total_gst']:.2f}", f"{s['gross_value']:.2f}",
                ])
            filename = f"FinovaPOS_GSTR1_B2CS_{date_suffix}.csv"

        elif export_type == 'stock_ownership':
            from .reports import AnalyticsInventoryHealthView
            view = AnalyticsInventoryHealthView()
            view.request = request
            res = view.get(request)
            writer.writerow([
                'Owner / Vendor', 'Ownership Category', 'SKUs', 'Units on Shelf',
                'Stock Cost Value (Rs.)', 'Stock Retail/MRP Value (Rs.)', 'Share (%)',
                'Commission (%)', 'Period Sales (Rs.)', 'Commission Earned (Rs.)', 'Pending Payable / AP (Rs.)',
            ])
            for r in res.data.get('stock_ownership_by_vendor', []):
                writer.writerow([
                    r['owner_name'], r['owner_label'], r['sku_count'], r['units_on_shelf'],
                    f"{r['cost_value']:.2f}", f"{r['retail_value']:.2f}", f"{r['share_pct']:.1f}%",
                    f"{r['commission_rate_pct']:.2f}%", f"{r['period_sales']:.2f}",
                    f"{r['commission_earned']:.2f}", f"{r['pending_payable']:.2f}",
                ])
            filename = f"FinovaPOS_Stock_Ownership_Valuation_{date_suffix}.csv"

        elif export_type == 'pay_later':
            from .reports import AnalyticsCustomersReportView
            view = AnalyticsCustomersReportView()
            view.request = request
            res = view.get(request)
            pls = res.data.get('pay_later_summary') or {}
            writer.writerow(['Section', 'Customer / Metric', 'Mobile / Mode', 'Amount (Rs.)', 'Credit Limit (Rs.)', 'Details'])
            for k, lbl in (
                ('opening_due', 'Opening Pay Later Due'),
                ('new_credit_given', 'New Credit Granted (Period)'),
                ('recovered_cash', 'Recovered in Cash (Period)'),
                ('recovered_upi_bank', 'Recovered in UPI / Bank (Period)'),
                ('recovered_total', 'Total Credit Recovered (Period)'),
                ('closing_live_due', 'Closing Live Market Receivable'),
            ):
                writer.writerow(['SUMMARY', lbl, '-', f"{float(pls.get(k) or 0):.2f}", '-', ''])
            for c in res.data.get('pay_later_customers', []):
                lim_s = f"{float(c['credit_limit']):.2f}" if c.get('credit_limit') is not None else 'No Limit'
                writer.writerow(['CUSTOMER_DUE', c['name'], c['phone'], f"{float(c['total_due'] or 0):.2f}", lim_s, f"Age: {c.get('age_days') or '-'}d"])
            for col in res.data.get('recent_pay_later_collections', []):
                writer.writerow(['RECOVERY', col['customer_name'], f"{col['phone']} ({col['mode']})", f"{float(col['amount'] or 0):.2f}", '-', f"{str(col.get('date') or '')[:10]} {col.get('description') or ''}"])
            filename = f"FinovaPOS_Pay_Later_Credit_Statement_{date_suffix}.csv"

        elif export_type == 'abc':
            from .reports import AnalyticsInventoryHealthView
            view = AnalyticsInventoryHealthView()
            view.request = request
            res = view.get(request)
            writer.writerow(['Class', 'Product Name', 'Revenue (Rs.)', 'Share (%)', 'Cumulative (%)'])
            for r in res.data.get('abc_classification', []):
                writer.writerow([r['abc_class'], r['name'], f"{r['revenue']:.2f}", f"{r['share_pct']:.2f}%", f"{r['cumulative_pct']:.2f}%"])
            filename = f"FinovaPOS_ABC_Pareto_{date_suffix}.csv"

        elif export_type == 'tally_xml':
            from xml.sax.saxutils import escape as xml_esc
            from .reports import AnalyticsGstReportView
            view = AnalyticsGstReportView()
            view.request = request
            res = view.get(request)
            invs = res.data.get('invoice_register', [])
            store_name = 'FinovaPOS Store'
            if store_id:
                st_obj = Store.objects.filter(id=store_id).first()
                if st_obj:
                    store_name = st_obj.pos_display_name or st_obj.name or store_name
            vouchers = []
            for iv in invs:
                dt_raw = str(iv.get('date') or '')[:10].replace('-', '') or datetime.now().strftime('%Y%m%d')
                inv_no = xml_esc(str(iv.get('invoice_number') or ''))
                party = xml_esc(str(iv.get('customer_name') or 'Cash'))
                tot = float(iv.get('total_amount') or 0)
                taxable = float(iv.get('taxable_value') or tot)
                cgst = float(iv.get('cgst_amount') or 0)
                sgst = float(iv.get('sgst_amount') or 0)
                vouchers.append(
                    f"<TALLYMESSAGE xmlns:UDF='TallyUDF'><VOUCHER VCHTYPE='Sales' ACTION='Create'>"
                    f"<DATE>{dt_raw}</DATE><VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>"
                    f"<VOUCHERNUMBER>{inv_no}</VOUCHERNUMBER><PARTYLEDGERNAME>{party}</PARTYLEDGERNAME>"
                    f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{party}</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-{tot:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                    f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Sales Account</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{taxable:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                    + (f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Output CGST</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{cgst:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>" if cgst > 0 else "")
                    + (f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Output SGST</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{sgst:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>" if sgst > 0 else "")
                    + "</VOUCHER></TALLYMESSAGE>"
                )
            xml_body = (
                "<?xml version='1.0' encoding='UTF-8'?>"
                "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
                f"<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>"
                f"<STATICVARIABLES><SVCURRENTCOMPANY>{xml_esc(store_name)}</SVCURRENTCOMPANY></STATICVARIABLES>"
                f"</REQUESTDESC><REQUESTDATA>{''.join(vouchers)}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
            )
            resp = HttpResponse(xml_body, content_type='application/xml; charset=utf-8')
            resp['Content-Disposition'] = f'attachment; filename="FinovaPOS_Tally_Prime_{date_suffix}.xml"'
            return resp

        elif export_type == 'ca_excel':
            from .reports import AnalyticsCustomersReportView, AnalyticsGstReportView, AnalyticsInventoryHealthView, AnalyticsOperationsView
            ov_v = AnalyticsOverviewView(); ov_v.request = request; ov_d = ov_v.get(request).data.get('overview', {})
            gst_v = AnalyticsGstReportView(); gst_v.request = request; gst_d = gst_v.get(request).data
            sku_v = AnalyticsSKUsView(); sku_v.request = request; sku_d = sku_v.get(request).data.get('skus', [])
            inv_v = AnalyticsInventoryHealthView(); inv_v.request = request; inv_d = inv_v.get(request).data
            cu_v = AnalyticsCustomersReportView(); cu_v.request = request; cu_d = cu_v.get(request).data
            op_v = AnalyticsOperationsView(); op_v.request = request; op_d = op_v.get(request).data

            try:
                import openpyxl
                wb = openpyxl.Workbook()
                ws_pnl = wb.active
                ws_pnl.title = 'PnL_Summary'
                ws_pnl.append(['Metric', 'Value'])
                for k, val in ov_d.items():
                    ws_pnl.append(sanitize_csv_row([k.replace('_', ' ').title(), val]))

                ws_hsn = wb.create_sheet('GSTR1_HSN')
                ws_hsn.append(['HSN Code', 'GST %', 'Qty', 'Taxable', 'CGST', 'SGST', 'Total GST', 'Gross'])
                for s in gst_d.get('hsn_slabs', []):
                    ws_hsn.append(sanitize_csv_row([s['hsn_code'], s['gst_rate'], s['qty'], s['taxable_value'], s['cgst_amount'], s['sgst_amount'], s['total_gst'], s['gross_value']]))

                ws_b2cs = wb.create_sheet('GSTR1_B2CS')
                ws_b2cs.append(['GST %', 'Taxable', 'CGST', 'SGST', 'Total GST', 'Gross'])
                for s in gst_d.get('b2cs_slabs', []):
                    ws_b2cs.append(sanitize_csv_row([s['gst_rate'], s['taxable_value'], s['cgst_amount'], s['sgst_amount'], s['total_gst'], s['gross_value']]))

                ws_inv = wb.create_sheet('Tax_Invoices')
                ws_inv.append(['Invoice #', 'Date', 'Channel', 'Customer', 'Payment', 'Taxable', 'CGST', 'SGST', 'Total'])
                for iv in gst_d.get('invoice_register', []):
                    ws_inv.append(sanitize_csv_row([iv['invoice_number'], iv['date'][:10], iv['channel'], iv['customer_name'], iv['payment_method'], iv['taxable_value'], iv['cgst_amount'], iv['sgst_amount'], iv['total_amount']]))

                ws_sku = wb.create_sheet('SKU_Economics')
                ws_sku.append(['Product', 'Barcode', 'Units', 'Revenue', 'COGS', 'Profit', 'Margin %', 'Stock'])
                for s in sku_d:
                    ws_sku.append(sanitize_csv_row([s['name'], s['barcode'], s['units_sold'], s['revenue'], s['cogs'], s['profit'], s['margin_pct'], s['current_stock']]))

                ws_abc = wb.create_sheet('ABC_Pareto')
                ws_abc.append(['Class', 'Product', 'Revenue', 'Share %', 'Cumulative %'])
                for r in inv_d.get('abc_classification', []):
                    ws_abc.append(sanitize_csv_row([r['abc_class'], r['name'], r['revenue'], r['share_pct'], r['cumulative_pct']]))

                ws_cash = wb.create_sheet('Cashiers')
                ws_cash.append(['Cashier', 'Bills', 'Revenue', 'Discounts', 'AOV', 'Shifts'])
                for c in op_d.get('cashier_performance', []):
                    ws_cash.append(sanitize_csv_row([c['name'], c['bills'], c['revenue'], c['discounts'], c['aov'], c['shifts']]))

                ws_own = wb.create_sheet('Stock_Ownership')
                ws_own.append(['Owner / Vendor', 'Ownership Type', 'SKUs', 'Units', 'Cost Value', 'Retail Value', 'Share %', 'Comm %', 'Period Sales', 'Comm Earned', 'Pending Payable'])
                for r in inv_d.get('stock_ownership_by_vendor', []):
                    ws_own.append(sanitize_csv_row([r['owner_name'], r['owner_label'], r['sku_count'], r['units_on_shelf'], r['cost_value'], r['retail_value'], r['share_pct'], r['commission_rate_pct'], r['period_sales'], r['commission_earned'], r['pending_payable']]))

                ws_pl = wb.create_sheet('Pay_Later_Credit')
                ws_pl.append(['Customer', 'Mobile', 'Live Due', 'Credit Limit', 'Used %', 'Age Days'])
                for c in cu_d.get('pay_later_customers', []):
                    ws_pl.append(sanitize_csv_row([c['name'], c['phone'], c['total_due'], c.get('credit_limit') or '', c.get('utilized_pct') or '', c.get('age_days') or '']))

                buf = io.BytesIO()
                wb.save(buf)
                resp = HttpResponse(buf.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                resp['Content-Disposition'] = f'attachment; filename="FinovaPOS_CA_Audit_Pack_{date_suffix}.xlsx"'
                return resp
            except ImportError:
                import zipfile
                zbuf = io.BytesIO()
                with zipfile.ZipFile(zbuf, 'w', zipfile.ZIP_DEFLATED) as zf:
                    def _csv_str(hdrs, rows):
                        b = io.StringIO(); b.write('\ufeff'); cw = csv.writer(b); cw.writerow(sanitize_csv_row(hdrs))
                        for rr in rows:
                            cw.writerow(sanitize_csv_row(rr))
                        return b.getvalue()
                    zf.writestr('01_PnL_Summary.csv', _csv_str(['Metric', 'Value'], [[k, v] for k, v in ov_d.items()]))
                    zf.writestr('02_GSTR1_HSN.csv', _csv_str(['HSN', 'GST%', 'Qty', 'Taxable', 'CGST', 'SGST', 'Total GST', 'Gross'], [[s['hsn_code'], s['gst_rate'], s['qty'], s['taxable_value'], s['cgst_amount'], s['sgst_amount'], s['total_gst'], s['gross_value']] for s in gst_d.get('hsn_slabs', [])]))
                    zf.writestr('03_GSTR1_B2CS.csv', _csv_str(['GST%', 'Taxable', 'CGST', 'SGST', 'Total GST', 'Gross'], [[s['gst_rate'], s['taxable_value'], s['cgst_amount'], s['sgst_amount'], s['total_gst'], s['gross_value']] for s in gst_d.get('b2cs_slabs', [])]))
                    zf.writestr('04_Tax_Invoices.csv', _csv_str(['Invoice#', 'Date', 'Customer', 'Taxable', 'CGST', 'SGST', 'Total'], [[iv['invoice_number'], iv['date'][:10], iv['customer_name'], iv['taxable_value'], iv['cgst_amount'], iv['sgst_amount'], iv['total_amount']] for iv in gst_d.get('invoice_register', [])]))
                resp = HttpResponse(zbuf.getvalue(), content_type='application/zip')
                resp['Content-Disposition'] = f'attachment; filename="FinovaPOS_CA_Audit_Pack_{date_suffix}.zip"'
                return resp

        elif export_type == 'operations':
            from .reports import AnalyticsOperationsView
            view = AnalyticsOperationsView()
            view.request = request
            res = view.get(request)
            writer.writerow(['Cashier', 'Bills', 'Revenue (Rs.)', 'Discounts (Rs.)', 'Avg Bill (Rs.)', 'Shifts'])
            for c in res.data.get('cashier_performance', []):
                writer.writerow([
                    c['name'], c['bills'], f"{c['revenue']:.2f}",
                    f"{c['discounts']:.2f}", f"{c['aov']:.2f}", c['shifts'],
                ])
            filename = f"FinovaPOS_Operations_Report_{date_suffix}.csv"

        else: # PnL summary
            view = AnalyticsOverviewView()
            view.request = request
            res = view.get(request)
            ov = res.data.get('overview', {})

            writer.writerow(['FinovaPOS Retail P&L Metric', 'Amount (Rs.) / Ratio'])
            writer.writerow(['Gross Sales Turnover', f"{ov.get('total_revenue', 0.0):.2f}"])
            writer.writerow(['Cost of Goods Sold (COGS)', f"{ov.get('cogs', 0.0):.2f}"])
            writer.writerow(['Gross Profit', f"{ov.get('gross_profit', 0.0):.2f}"])
            writer.writerow(['Gross Profit Margin (%)', f"{ov.get('gross_margin_pct', 0.0):.2f}%"])
            writer.writerow(['Carry Bag Revenue', f"{ov.get('carry_bag_revenue', 0.0):.2f}"])
            writer.writerow(['Discounts Granted (Total)', f"{ov.get('total_discounts_granted', 0.0):.2f}"])
            writer.writerow(['  - POS Loyalty Milestone Discounts', f"{ov.get('loyalty_discounts_granted', 0.0):.2f}"])
            writer.writerow(['  - POS Custom (F2) Discounts', f"{ov.get('pos_custom_discounts_granted', 0.0):.2f}"])
            writer.writerow(['  - Online Coupon Discounts', f"{ov.get('online_coupon_discounts_granted', 0.0):.2f}"])
            writer.writerow(['Store Operational OpEx', f"{ov.get('store_opex', 0.0):.2f}"])
            writer.writerow(['Inbound Transport Freight', f"{ov.get('transport_freight', 0.0):.2f}"])
            writer.writerow(['Total Operating Expenses', f"{ov.get('operating_expenses', 0.0):.2f}"])
            writer.writerow(['Net Operating Profit (EBITDA)', f"{ov.get('net_operating_profit', 0.0):.2f}"])
            writer.writerow(['Net Profit Margin (%)', f"{ov.get('net_margin_pct', 0.0):.2f}%"])
            writer.writerow(['Total Orders Billed', ov.get('total_orders', 0)])
            writer.writerow(['Total Units Sold', ov.get('total_units_sold', 0)])
            writer.writerow(['Average Order Value (AOV)', f"{ov.get('aov', 0.0):.2f}"])
            filename = f"FinovaPOS_PnL_Summary_{date_suffix}.csv"

        response = HttpResponse(output.getvalue(), content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response
