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

        # Inventory Asset Valuation at Cost Price (scoped to ONLINE/CONSOLIDATED)
        inv_q = (
            Inventory.objects.filter(on_hand__gt=F('quarantined'))
            .exclude(bin__shelf__rack__zone__code__iexact='DMG')
        )
        if channel == 'POS':
            inv_q = inv_q.none()
        elif store_id:
            inv_q = inv_q.filter(store_id=store_id)
        
        # Calculate asset valuation: max(0, on_hand - quarantined) * purchase_price
        inventory_batches = (
            inv_q.values('on_hand', 'quarantined', 'batch__purchase_price', 'product__mrp')
        )
        total_inventory_asset_valuation = 0.0
        for ib in inventory_batches:
            on_h = float(ib['on_hand'] or 0.0)
            quar = float(ib['quarantined'] or 0.0)
            stock = max(0.0, on_h - quar)
            cost = float(ib['batch__purchase_price'] or 0.0)
            if cost <= 0:
                cost = float(ib['product__mrp'] or 0.0) * 0.75 # Conservative fallback
            total_inventory_asset_valuation += (stock * cost)

        from pos.models import PosItem
        pos_inv_q = PosItem.objects.filter(is_active=True, stock_quantity__gt=0)
        if store_id:
            pos_inv_q = pos_inv_q.filter(store_id=store_id)
        for pi in pos_inv_q.values('stock_quantity', 'purchase_cost', 'selling_price', 'mrp'):
            p_qty = float(pi['stock_quantity'] or 0.0)
            p_cost = float(pi['purchase_cost'] or 0.0)
            if p_cost <= 0:
                p_cost = float(pi['selling_price'] or pi['mrp'] or 0.0) * 0.75
            total_inventory_asset_valuation += (p_qty * p_cost)

        total_inventory_asset_valuation = round(total_inventory_asset_valuation, 2)

        # Accounts Payable to Vendors (Unsettled Dues)
        delivered_items = self.get_delivered_items(delivered_orders)
        unsettled_vendor_payables = float(
            delivered_items.filter(vendor__vendor_type='CONSIGNMENT_PARTNER', is_vendor_settled=False)
            .aggregate(t=Sum('vendor_payout'))['t'] or Decimal('0.00')
        )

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

        # GST Output Tax Breakdown
        # If business is GST-exempt (store has no registered GSTIN and no explicit order tax charged),
        # output tax liability is strictly ₹0.00 and 100% of gross sales is recognized as business turnover.
        gross_turnover = float(delivered_orders.aggregate(t=Sum('total_amount'))['t'] or Decimal('0.00'))
        total_order_tax = float(delivered_orders.aggregate(t=Sum('tax'))['t'] or Decimal('0.00'))

        store_has_gst = False
        if store_id:
            store_has_gst = bool(Store.objects.filter(id=store_id).exclude(gstin='').exclude(gstin__isnull=True).exists())
        else:
            store_has_gst = bool(Store.objects.exclude(gstin='').exclude(gstin__isnull=True).exists())

        if total_order_tax > 0:
            total_gst_collected = round(total_order_tax, 2)
            taxable_turnover = round(gross_turnover - total_gst_collected, 2)
            cgst_collected = round(total_gst_collected / 2.0, 2)
            sgst_collected = round(total_gst_collected / 2.0, 2)
        elif store_has_gst:
            # Standard retail FMCG inclusive 5% GST estimation (CGST 2.5% + SGST 2.5%)
            taxable_turnover = round(gross_turnover / 1.05, 2)
            total_gst_collected = round(gross_turnover - taxable_turnover, 2)
            cgst_collected = round(total_gst_collected / 2.0, 2)
            sgst_collected = round(total_gst_collected / 2.0, 2)
        else:
            # GST-exempt / Small Retailer Threshold
            taxable_turnover = gross_turnover
            total_gst_collected = 0.0
            cgst_collected = 0.0
            sgst_collected = 0.0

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
                    'cash_in_till': total_realized_cash,
                    'bank_and_upi_in_transit': total_bank_inflows,
                    'accounts_receivable_pay_later': pay_later_sales,
                    'inventory_asset_valuation_at_cost': total_inventory_asset_valuation,
                },
                'liabilities': {
                    'accounts_payable_to_vendors': unsettled_vendor_payables,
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
        writer = csv.writer(output)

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
            filename = f"ExiDash_Brands_Report_{date_suffix}.csv"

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
            filename = f"ExiDash_Categories_Report_{date_suffix}.csv"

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
            filename = f"ExiDash_SKU_Economics_{date_suffix}.csv"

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
            filename = f"ExiDash_Vendor_Performance_{date_suffix}.csv"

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
            filename = f"ExiDash_Accounting_Ledger_{date_suffix}.csv"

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
            filename = f"ExiDash_Discounts_Loyalty_Report_{date_suffix}.csv"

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
            filename = f"ExiDash_GST_HSN_Report_{date_suffix}.csv"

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
            filename = f"ExiDash_Customers_Report_{date_suffix}.csv"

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
            filename = f"ExiDash_Inventory_Health_{date_suffix}.csv"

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
            filename = f"ExiDash_Operations_Report_{date_suffix}.csv"

        else: # PnL summary
            view = AnalyticsOverviewView()
            view.request = request
            res = view.get(request)
            ov = res.data.get('overview', {})

            writer.writerow(['ExiDash Retail P&L Metric', 'Amount (Rs.) / Ratio'])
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
            filename = f"ExiDash_PnL_Summary_{date_suffix}.csv"

        response = HttpResponse(output.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response
