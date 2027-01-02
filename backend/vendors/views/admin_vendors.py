from decimal import Decimal
import uuid
from django.db import transaction
from django.db.models import Sum, Q, F
from django.utils import timezone
from django.contrib.auth import get_user_model
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, SAFE_METHODS

User = get_user_model()

from exidash_backend.pagination import AdminPagination
from core.permissions import (
    IsStaffOrAdmin,
    IsManagerOrAdmin,
    IsAccountantOrAdmin,
    IsFinanceOrInventoryOrManager,
    IsInventoryOrAdmin,
)
from ..models import (
    Vendor,
    VendorSettlement,
    DistributorInvoice,
    CategoryCommissionSlab,
    PartnerCategoryAgreement,
    PartnerApplication,
)
from ..serializers import (
    VendorSerializer,
    VendorSettlementSerializer,
    DistributorInvoiceSerializer,
    CategoryCommissionSlabSerializer,
    PartnerCategoryAgreementSerializer,
    PartnerApplicationSerializer,
)
from inventory.models import Inventory
from orders.models import OrderItem
from warehouse.models import Store
from .partner_auth import _clean_phone_10, _phone_variants_q


class VendorViewSet(viewsets.ModelViewSet):
    queryset = Vendor.objects.all().prefetch_related('supplied_brands').order_by('-id')
    serializer_class = VendorSerializer
    permission_classes = [IsInventoryOrAdmin]
    pagination_class = AdminPagination

    def get_permissions(self):
        if self.action == 'settle':
            return [IsAccountantOrAdmin()]
        if self.request.method in SAFE_METHODS:
            return [IsStaffOrAdmin()]
        return [IsInventoryOrAdmin()]

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        from core.utils.stores import resolve_authorized_store_id
        try:
            sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
            if not err and sid:
                ctx['store_id'] = sid
        except Exception:
            pass
        return ctx

    def get_queryset(self):
        from core.utils.tenant_scope import filter_queryset_by_tenant
        qs = filter_queryset_by_tenant(super().get_queryset(), self.request)
        search = self.request.query_params.get('search')
        if search:
            search = search.strip()
            qs = qs.filter(
                Q(name__icontains=search) |
                Q(phone__icontains=search) |
                Q(contact_person__icontains=search) |
                Q(pan_number__icontains=search) |
                Q(gstin__icontains=search) |
                Q(city__icontains=search) |
                Q(supplied_brands__name__icontains=search)
            ).distinct()
        vendor_type = self.request.query_params.get('vendor_type')
        if vendor_type and vendor_type.upper() != 'ALL':
            qs = qs.filter(vendor_type=vendor_type.upper())
        brand_id = self.request.query_params.get('brand_id')
        if brand_id and str(brand_id).isdigit():
            qs = qs.filter(supplied_brands__id=int(brand_id)).distinct()
        is_active = self.request.query_params.get('is_active')
        if is_active is not None and is_active != '':
            qs = qs.filter(is_active=str(is_active).lower() in ['true', '1'])
        return qs

    def perform_create(self, serializer):
        from core.utils.tenant_scope import resolve_create_tenant
        serializer.save(tenant=resolve_create_tenant(self.request))

    @action(detail=True, methods=['get'], url_path='ledger')
    def ledger(self, request, pk=None):
        """
        Complete chronological vendor account statement combining:
        - Distributor Invoices (credit bills)
        - Purchase Orders
        - Consignment Settlements
        - Recent GRNs / Inbounds
        """
        from core.utils.stores import resolve_authorized_store_id
        from inventory.models import PurchaseOrder, GoodsReceiptNote
        vendor = self.get_object()
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err

        entries = []

        inv_qs = vendor.distributor_invoices.select_related('store').order_by('-invoice_date', '-id')
        if sid:
            inv_qs = inv_qs.filter(store_id=sid)
        total_invoiced = Decimal('0.00')
        total_inv_paid = Decimal('0.00')
        for inv in inv_qs[:100]:
            total_invoiced += inv.total_amount or Decimal('0.00')
            total_inv_paid += inv.paid_amount or Decimal('0.00')
            entries.append({
                'type': 'INVOICE',
                'date': str(inv.invoice_date),
                'ref': inv.invoice_number,
                'store_name': inv.store.name if inv.store else '',
                'amount': float(inv.total_amount or 0),
                'paid': float(inv.paid_amount or 0),
                'remaining': float(inv.remaining_amount),
                'status': 'OVERDUE' if (inv.status != 'PAID' and inv.is_overdue) else inv.status,
                'notes': inv.notes or '',
                'due_date': str(inv.due_date) if inv.due_date else None,
            })

        po_qs = PurchaseOrder.objects.filter(vendor=vendor).select_related('store').order_by('-created_at')
        if sid:
            po_qs = po_qs.filter(store_id=sid)
        open_pos = 0
        for po in po_qs[:50]:
            if po.status in ('DRAFT', 'CONFIRMED', 'DISPATCHED_WHATSAPP', 'PARTIALLY_RECEIVED'):
                open_pos += 1
            entries.append({
                'type': 'PO',
                'date': timezone.localtime(po.created_at).strftime('%Y-%m-%d'),
                'ref': po.po_number,
                'store_name': po.store.name if po.store else '',
                'amount': float(po.total_estimated_amount or 0),
                'paid': 0.0,
                'remaining': 0.0,
                'status': po.status,
                'notes': po.notes or '',
                'due_date': str(po.expected_delivery_date) if po.expected_delivery_date else None,
            })

        set_qs = vendor.settlements.select_related('store').order_by('-settled_at')
        if sid:
            set_qs = set_qs.filter(Q(store_id=sid) | Q(store__isnull=True))
        total_settled = Decimal('0.00')
        for s in set_qs[:50]:
            total_settled += s.paid_amount or Decimal('0.00')
            entries.append({
                'type': 'SETTLEMENT',
                'date': timezone.localtime(s.settled_at).strftime('%Y-%m-%d'),
                'ref': s.settlement_number,
                'store_name': s.store.name if s.store else '',
                'amount': float(s.total_sales_amount or 0),
                'paid': float(s.paid_amount or 0),
                'remaining': 0.0,
                'status': s.status,
                'notes': f"{s.payment_method}{(' · ' + s.transaction_reference) if s.transaction_reference else ''}",
                'due_date': None,
            })

        grn_qs = GoodsReceiptNote.objects.filter(vendor=vendor).select_related('store').order_by('-received_at', '-id')
        if sid:
            grn_qs = grn_qs.filter(store_id=sid)
        for g in grn_qs[:50]:
            entries.append({
                'type': 'GRN',
                'date': timezone.localtime(g.received_at).strftime('%Y-%m-%d') if g.received_at else '',
                'ref': g.grn_number,
                'store_name': g.store.name if g.store else '',
                'amount': float(g.distributor_bill_amount or 0),
                'paid': 0.0,
                'remaining': 0.0,
                'status': g.status or 'RECEIVED',
                'notes': g.distributor_invoice_number or g.notes or '',
                'due_date': str(g.due_date) if g.due_date else None,
            })

        entries.sort(key=lambda e: e['date'] or '', reverse=True)

        return Response({
            'vendor_id': vendor.id,
            'vendor_name': vendor.name,
            'vendor_type': vendor.vendor_type,
            'phone': vendor.phone,
            'gstin': vendor.gstin or '',
            'credit_period_days': vendor.credit_period_days,
            'summary': {
                'total_invoiced': float(total_invoiced),
                'total_invoice_paid': float(total_inv_paid),
                'invoice_balance_due': float(max(Decimal('0.00'), total_invoiced - total_inv_paid)),
                'open_po_count': open_pos,
                'total_settled_payout': float(total_settled),
                'entries_count': len(entries),
            },
            'entries': entries[:150],
        })

    def destroy(self, request, *args, **kwargs):
        user_role = getattr(request.user, 'role', '')
        if user_role not in ['ADMIN', 'CEO'] and not getattr(request.user, 'is_superuser', False):
            return Response(
                {"error": "Permission Denied: Only Admins and CEOs are authorized to delete suppliers."},
                status=status.HTTP_403_FORBIDDEN
            )
        vendor = self.get_object()
        unsettled = OrderItem.objects.filter(vendor=vendor, is_vendor_settled=False, order__status='DELIVERED', is_cancelled=False).exists()
        if unsettled:
            return Response({
                'error': f'Cannot delete "{vendor.name}" because there are unsettled sales payouts pending. Please settle them first or deactivate the supplier.'
            }, status=status.HTTP_400_BAD_REQUEST)
        unpaid_invoices = vendor.distributor_invoices.exclude(status='PAID').exists()
        if unpaid_invoices:
            return Response({
                'error': f'Cannot delete "{vendor.name}" because there are unpaid distributor invoices pending. Please clear invoices first or deactivate the supplier.'
            }, status=status.HTTP_400_BAD_REQUEST)
        return super().destroy(request, *args, **kwargs)

    @action(detail=False, methods=['get'], permission_classes=[IsStaffOrAdmin])
    def active_list(self, request):
        """
        Lightweight list of active vendors for Inbound / Dropdowns (tenant-scoped).
        Available to authenticated internal staff only.
        """
        from core.utils.tenant_scope import filter_queryset_by_tenant
        vendors = filter_queryset_by_tenant(Vendor.objects.filter(is_active=True), request).values(
            'id', 'name', 'phone', 'vendor_type', 'credit_period_days', 'default_commission_percentage'
        )
        return Response(list(vendors))

    @action(detail=True, methods=['get'])
    def products(self, request, pk=None):
        """
        Returns all catalog items and live warehouse inventory associated with this vendor.
        Strictly scoped to authorized stores for non-admin managers.
        """
        from core.utils.stores import resolve_authorized_store_id
        vendor = self.get_object()
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err

        inv_filter = (Q(vendor=vendor) | Q(vendor__isnull=True)) if getattr(vendor, 'vendor_type', '') == 'WHOLESALER_STOCKIST' else Q(vendor=vendor)
        inv_qs = Inventory.objects.filter(inv_filter).select_related('product', 'store', 'bin', 'batch')
        if store_id:
            inv_qs = inv_qs.filter(store_id=store_id)

        items_map = {}
        for inv in inv_qs:
            prod = inv.product
            if not prod:
                continue
            key = f"{inv.store_id}_{prod.id}_{inv.batch_id or 'none'}"
            if key not in items_map:
                items_map[key] = {
                    'inventory_id': inv.id,
                    'store_id': inv.store_id,
                    'store_name': inv.store.name if inv.store else None,
                    'product_id': prod.id,
                    'product_name': prod.name,
                    'sku': prod.sku or prod.barcode or f"PROD-{prod.id}",
                    'barcode': prod.barcode or '',
                    'category_name': prod.category.name if prod.category else None,
                    'mrp': float(inv.batch.mrp if inv.batch and inv.batch.mrp else prod.mrp or 0.0),
                    'cost_price': float(inv.batch.purchase_price if inv.batch else 0.0),
                    'batch_number': inv.batch.batch_number if inv.batch else None,
                    'expiry_date': str(inv.batch.expiry_date) if inv.batch and inv.batch.expiry_date else None,
                    'bin_location': inv.bin.barcode if inv.bin else 'UNASSIGNED',
                    'on_hand': float(inv.on_hand),
                    'available': float(inv.available),
                    'quarantined': float(inv.quarantined),
                }
            else:
                items_map[key]['on_hand'] += float(inv.on_hand)
                items_map[key]['available'] += float(inv.available)

        from pos.models import PosItem
        pos_qs = PosItem.objects.filter(vendor=vendor, linked_online_product__isnull=True, is_active=True).select_related('category', 'store')
        if store_id:
            pos_qs = pos_qs.filter(store_id=store_id)
        for pit in pos_qs:
            items_map[f"pos_{pit.store_id}_{pit.id}"] = {
                'inventory_id': f"pos_{pit.id}",
                'store_id': pit.store_id,
                'store_name': pit.store.name if pit.store else None,
                'product_id': f"pos_{pit.id}",
                'product_name': f"{pit.name} (POS Only)",
                'sku': pit.barcode,
                'barcode': pit.barcode,
                'category_name': pit.category.name if pit.category else 'POS Counter',
                'mrp': float(pit.mrp or pit.selling_price or 0.0),
                'cost_price': float(pit.purchase_cost or 0.0),
                'batch_number': 'POS-COUNTER',
                'expiry_date': str(pit.expiry_date) if pit.expiry_date else None,
                'bin_location': 'POS-COUNTER',
                'on_hand': float(pit.stock_quantity or 0.0),
                'available': float(pit.stock_quantity or 0.0),
                'quarantined': 0.0,
            }

        return Response({
            'vendor_id': vendor.id,
            'vendor_name': vendor.name,
            'commission_rate': float(vendor.default_commission_percentage),
            'total_items_count': len(items_map),
            'products': list(items_map.values())
        })

    @action(detail=True, methods=['get'])
    def settlement_preview(self, request, pk=None):
        """
        Calculates all delivered order items that have not yet been settled with this vendor.
        Gives a complete breakdown: Total Sales, Platform Commission (Our cut), and Net Amount to Pay.
        """
        vendor = self.get_object()
        unsettled_items = OrderItem.objects.filter(
            vendor=vendor,
            order__status='DELIVERED',
            is_cancelled=False,
            is_vendor_settled=False
        ).select_related('order', 'product').order_by('-order__created_at')

        total_sales = Decimal('0.00')
        total_commission = Decimal('0.00')
        total_payout = Decimal('0.00')

        item_list = []
        for item in unsettled_items:
            item_gross = (item.price * item.quantity).quantize(Decimal('0.01'))
            item_comm = item.commission_amount if item.commission_amount > Decimal('0.00') else (item_gross * (vendor.default_commission_percentage / Decimal('100.00'))).quantize(Decimal('0.01'))
            item_net = item.vendor_payout if item.vendor_payout > Decimal('0.00') else (item_gross - item_comm)

            total_sales += item_gross
            total_commission += item_comm
            total_payout += item_net

            item_list.append({
                'order_item_id': item.id,
                'order_id': item.order.order_id or str(item.order.id),
                'order_date': item.order.created_at.strftime('%Y-%m-%d %H:%M'),
                'order_type': item.order.order_type,
                'product_name': item.product_name,
                'quantity': item.quantity,
                'price': float(item.price),
                'gross_total': float(item_gross),
                'commission_amount': float(item_comm),
                'vendor_payout': float(item_net)
            })

        return Response({
            'vendor_id': vendor.id,
            'vendor_name': vendor.name,
            'commission_rate': float(vendor.default_commission_percentage),
            'unsettled_items_count': len(item_list),
            'total_sales_amount': float(total_sales),
            'commission_amount': float(total_commission),
            'net_payable': float(total_payout),
            'items': item_list
        })

    @action(detail=True, methods=['get'])
    def sales_history(self, request, pk=None):
        """
        Comprehensive audit log of all sold items for this consignment vendor / distributor.
        Scoped to authorized stores for non-admin staff.
        """
        from core.utils.stores import resolve_authorized_store_id
        vendor = self.get_object()
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        status_filter = (request.query_params.get('status') or 'ALL').upper()
        search = (request.query_params.get('search') or request.query_params.get('q') or '').strip()

        qs = OrderItem.objects.filter(
            vendor=vendor,
            is_cancelled=False
        ).exclude(order__status='CANCELLED').select_related('order', 'order__store', 'product', 'pos_item', 'settlement').order_by('-order__created_at')

        # Filter by authorized store if resolved
        if store_id:
            qs = qs.filter(order__store_id=store_id)

        # Filter by settlement status
        if status_filter == 'SETTLED':
            qs = qs.filter(is_vendor_settled=True)
        elif status_filter == 'UNSETTLED':
            qs = qs.filter(is_vendor_settled=False)

        # Apply search filter
        if search:
            qs = qs.filter(
                Q(product_name__icontains=search) |
                Q(order__order_id__icontains=search) |
                Q(order__invoice_number__icontains=search) |
                Q(product__barcode__icontains=search) |
                Q(product__sku__icontains=search) |
                Q(pos_item__barcode__icontains=search)
            )

        # Lifetime Summary KPI Calculations across all non-cancelled vendor sales
        all_vendor_items = OrderItem.objects.filter(vendor=vendor, is_cancelled=False).exclude(order__status='CANCELLED')
        if store_id:
            all_vendor_items = all_vendor_items.filter(order__store_id=store_id)

        total_units_sold = 0
        total_gross_sales = Decimal('0.00')
        total_commission_earned = Decimal('0.00')
        total_payout_amount = Decimal('0.00')
        settled_payout_amount = Decimal('0.00')
        unsettled_payout_amount = Decimal('0.00')

        comm_pct = Decimal(str(vendor.default_commission_percentage or 0.00))

        for it in all_vendor_items:
            qty = it.quantity or 1
            total_units_sold += qty
            gross = (it.price * qty).quantize(Decimal('0.01'))
            total_gross_sales += gross
            
            comm = it.commission_amount if it.commission_amount > Decimal('0.00') else (gross * (comm_pct / Decimal('100.00'))).quantize(Decimal('0.01'))
            payout = it.vendor_payout if it.vendor_payout > Decimal('0.00') else (gross - comm)
            
            total_commission_earned += comm
            total_payout_amount += payout
            if it.is_vendor_settled:
                settled_payout_amount += payout
            else:
                unsettled_payout_amount += payout

        # Format item list
        items_list = []
        for it in qs:
            qty = it.quantity or 1
            gross = (it.price * qty).quantize(Decimal('0.01'))
            comm = it.commission_amount if it.commission_amount > Decimal('0.00') else (gross * (comm_pct / Decimal('100.00'))).quantize(Decimal('0.01'))
            payout = it.vendor_payout if it.vendor_payout > Decimal('0.00') else (gross - comm)

            order_obj = it.order
            store_obj = getattr(order_obj, 'store', None)

            items_list.append({
                'order_item_id': it.id,
                'order_id': order_obj.order_id or str(order_obj.id),
                'invoice_number': order_obj.invoice_number or order_obj.order_id or str(order_obj.id),
                'order_type': order_obj.order_type,
                'order_status': order_obj.status,
                'order_date': order_obj.created_at.strftime('%Y-%m-%d %H:%M'),
                'store_id': store_obj.id if store_obj else None,
                'store_name': (store_obj.pos_display_name or store_obj.name) if store_obj else 'Unknown Store',
                'product_id': it.product_id or (f"pos_{it.pos_item_id}" if it.pos_item_id else None),
                'product_name': it.product_name,
                'sku': (getattr(it.product, 'sku', '') or getattr(it.product, 'barcode', '')) if it.product else (it.pos_item.barcode if it.pos_item else ''),
                'barcode': getattr(it.product, 'barcode', '') if it.product else (it.pos_item.barcode if it.pos_item else ''),
                'quantity': qty,
                'unit_price': float(it.price),
                'gross_total': float(gross),
                'commission_rate': float(it.commission_rate if it.commission_rate > Decimal('0.00') else comm_pct),
                'commission_amount': float(comm),
                'vendor_payout': float(payout),
                'is_vendor_settled': it.is_vendor_settled,
                'settlement_number': it.settlement.settlement_number if it.settlement else None,
                'settled_at': it.settlement.settled_at.strftime('%Y-%m-%d %H:%M') if it.settlement and it.settlement.settled_at else None,
            })

        return Response({
            'vendor_id': vendor.id,
            'vendor_name': vendor.name,
            'vendor_phone': vendor.phone,
            'vendor_type': vendor.vendor_type,
            'commission_rate': float(comm_pct),
            'summary': {
                'total_units_sold': total_units_sold,
                'total_gross_sales': float(total_gross_sales),
                'total_commission_earned': float(total_commission_earned),
                'total_payout_amount': float(total_payout_amount),
                'settled_payout_amount': float(settled_payout_amount),
                'unsettled_payout_amount': float(unsettled_payout_amount),
            },
            'filtered_count': len(items_list),
            'items': items_list
        })

    @action(detail=True, methods=['post'], permission_classes=[IsAccountantOrAdmin])
    def settle(self, request, pk=None):
        """
        Finalizes vendor payout settlement.
        Generates a VendorSettlement record, marks all delivered unsettled order items as settled,
        and turns pending commission into official realized profit.
        """
        vendor_obj = self.get_object()
        from core.utils.stores import resolve_authorized_store_id
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err

        with transaction.atomic():
            vendor = Vendor.objects.select_for_update().get(pk=vendor_obj.pk)
            unsettled_items = OrderItem.objects.select_for_update().filter(
                vendor=vendor,
                order__status='DELIVERED',
                is_cancelled=False,
                is_vendor_settled=False
            )
            if sid:
                unsettled_items = unsettled_items.filter(order__store_id=sid)

            items_to_settle = list(unsettled_items)
            if not items_to_settle:
                return Response({'error': 'No unsettled orders found for this vendor.'}, status=status.HTTP_400_BAD_REQUEST)

            total_sales = Decimal('0.00')
            total_commission = Decimal('0.00')
            total_payout = Decimal('0.00')

            min_date = None
            max_date = None

            # Subtract any completed customer returns/refunds on these unsettled items so partner is never overpaid!
            from orders.models import CustomerReturnExchange
            ret_by_item = {}
            for row in (
                CustomerReturnExchange.objects.filter(
                    order_item_id__in=[i.id for i in items_to_settle],
                    status='COMPLETED',
                )
                .values('order_item_id')
                .annotate(rq=Sum('quantity'))
            ):
                ret_by_item[row['order_item_id']] = Decimal(str(row['rq'] or '0'))

            for item in items_to_settle:
                orig_qty = Decimal(str(item.quantity or 0))
                ret_qty = min(orig_qty, ret_by_item.get(item.id, Decimal('0')))
                net_qty = max(Decimal('0'), orig_qty - ret_qty)
                if net_qty <= Decimal('0'):
                    continue
                item_gross = (item.price * net_qty).quantize(Decimal('0.01'))
                if orig_qty > 0 and ret_qty > 0 and item.vendor_payout > Decimal('0.00'):
                    ratio = net_qty / orig_qty
                    item_comm = (item.commission_amount * ratio).quantize(Decimal('0.01'))
                    item_net = (item.vendor_payout * ratio).quantize(Decimal('0.01'))
                else:
                    item_comm = item.commission_amount if item.commission_amount > Decimal('0.00') else (item_gross * (vendor.default_commission_percentage / Decimal('100.00'))).quantize(Decimal('0.01'))
                    item_net = item.vendor_payout if item.vendor_payout > Decimal('0.00') else (item_gross - item_comm)

                # Persist frozen commission & payout fields before marking settled
                fields_to_update = []
                if item.commission_amount <= Decimal('0.00') and item_comm != item.commission_amount:
                    item.commission_amount = item_comm
                    fields_to_update.append('commission_amount')
                if item.vendor_payout <= Decimal('0.00') and item_net != item.vendor_payout:
                    item.vendor_payout = item_net
                    fields_to_update.append('vendor_payout')
                if fields_to_update:
                    item.save(update_fields=fields_to_update)

                total_sales += item_gross
                total_commission += item_comm
                total_payout += item_net

                dt = item.order.created_at
                if not min_date or dt < min_date:
                    min_date = dt
                if not max_date or dt > max_date:
                    max_date = dt

            payment_method = request.data.get('payment_method', 'UPI')
            transaction_ref = str(request.data.get('transaction_reference', '') or '').strip() or None
            notes = str(request.data.get('notes', '') or '').strip() or None
            
            raw_paid = request.data.get('paid_amount')
            if raw_paid is not None and str(raw_paid).strip() != '':
                try:
                    paid_amount = Decimal(str(raw_paid))
                    if not paid_amount.is_finite() or paid_amount < Decimal('0.00'):
                        transaction.set_rollback(True)
                        return Response({'error': 'Paid amount must be a valid non-negative number.'}, status=status.HTTP_400_BAD_REQUEST)
                except Exception:
                    transaction.set_rollback(True)
                    return Response({'error': 'Invalid paid_amount provided.'}, status=status.HTTP_400_BAD_REQUEST)
            else:
                paid_amount = total_payout

            settlement_uid = f"SET-{vendor.id}-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
            from warehouse.models import Store
            store = Store.objects.filter(id=sid).first() if sid else getattr(request.user, 'store', None)

            settlement = VendorSettlement.objects.create(
                tenant=getattr(store, 'tenant', None) or getattr(vendor, 'tenant', None),
                settlement_number=settlement_uid,
                vendor=vendor,
                store=store,
                period_start=min_date,
                period_end=max_date,
                total_sales_amount=total_sales,
                commission_amount=total_commission,
                net_payable=total_payout,
                paid_amount=paid_amount,
                payment_method=payment_method,
                transaction_reference=transaction_ref,
                status='SETTLED',
                settled_at=timezone.now(),
                settled_by=request.user,
                notes=notes
            )

            settled_count = len(items_to_settle)
            OrderItem.objects.filter(id__in=[i.id for i in items_to_settle]).update(
                is_vendor_settled=True,
                settlement=settlement
            )

            # Sync Cash Drawer payout into active counter shift when paid in CASH
            if str(payment_method or '').upper() == 'CASH' and store and paid_amount > Decimal('0.00'):
                try:
                    from core.accounting_services.shifts import record_shift_cash_movement
                    record_shift_cash_movement(
                        store=store,
                        amount=paid_amount,
                        tx_type='CASH_OUT',
                        reason=f"[VSET#{settlement.id}] Consignment Payout: {vendor.name} ({settlement.settlement_number})",
                        user=request.user,
                        counter_name=str(request.data.get('counter_name') or '').strip() or None,
                    )
                except Exception:
                    pass

            try:
                from core.utils.audit import record_audit_log
                record_audit_log(
                    action='VENDOR_SETTLEMENT',
                    summary=f'Settled ₹{paid_amount:.2f} with partner {vendor.name} ({settled_count} items, store comm ₹{total_commission:.2f})',
                    request=request,
                    store=store,
                    target_model='VendorSettlement',
                    target_id=settlement.settlement_number,
                    changes={'gross': float(total_sales), 'commission': float(total_commission), 'paid': float(paid_amount), 'method': payment_method},
                )
            except Exception:
                pass

            return Response({
                'message': f'Successfully settled ₹{paid_amount} with {vendor.name}.',
                'settlement_number': settlement.settlement_number,
                'total_sales_amount': float(settlement.total_sales_amount),
                'commission_amount': float(settlement.commission_amount),
                'paid_amount': float(settlement.paid_amount),
                'settled_at': settlement.settled_at.isoformat(),
                'items_count': settled_count
            }, status=status.HTTP_201_CREATED)


class VendorSettlementViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = VendorSettlement.objects.all().select_related('vendor', 'settled_by').order_by('-settled_at')
    serializer_class = VendorSettlementSerializer
    permission_classes = [IsAccountantOrAdmin]
    pagination_class = AdminPagination

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.stores import resolve_authorized_store_id
        from core.utils.tenant_scope import filter_queryset_by_tenant
        qs = filter_queryset_by_tenant(super().get_queryset(), self.request)
        vendor_id = self.request.query_params.get('vendor_id')
        if vendor_id:
            qs = qs.filter(vendor_id=vendor_id)
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(Q(store_id=sid) | Q(store__isnull=True))
        return qs


class DistributorInvoiceViewSet(viewsets.ModelViewSet):
    queryset = DistributorInvoice.objects.all().select_related('vendor', 'store', 'paid_by').order_by('due_date', '-id')
    serializer_class = DistributorInvoiceSerializer
    permission_classes = [IsFinanceOrInventoryOrManager]
    pagination_class = AdminPagination

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.stores import resolve_authorized_store_id
        from core.utils.tenant_scope import filter_queryset_by_tenant
        qs = filter_queryset_by_tenant(super().get_queryset(), self.request, field='vendor__tenant_id')
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(store_id=sid)
        vendor_id = self.request.query_params.get('vendor_id')
        if vendor_id:
            qs = qs.filter(vendor_id=vendor_id)
        status_param = self.request.query_params.get('status')
        if status_param:
            today = timezone.localtime(timezone.now()).date()
            status_upper = status_param.upper()
            if status_upper == 'OVERDUE':
                qs = qs.exclude(status='PAID').filter(
                    Q(status='OVERDUE') | Q(due_date__lt=today)
                )
            elif status_upper == 'UNPAID':
                qs = qs.filter(status='UNPAID', due_date__gte=today)
            else:
                qs = qs.filter(status=status_upper)
        search = self.request.query_params.get('search')
        if search:
            search = search.strip()
            qs = qs.filter(
                Q(invoice_number__icontains=search) |
                Q(vendor__name__icontains=search) |
                Q(transaction_reference__icontains=search)
            )
        return qs

    def perform_create(self, serializer):
        from core.utils.stores import resolve_authorized_store_id
        from rest_framework.exceptions import PermissionDenied
        req_store = serializer.validated_data.get('store')
        sid, err = resolve_authorized_store_id(
            self.request,
            raw_store_id=req_store.id if req_store else None,
            allow_global_for_admin=True,
        )
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        from warehouse.models import Store
        store = Store.objects.filter(id=sid).first() if sid else req_store
        if not store:
            store = Store.objects.filter(is_active=True).exclude(store_type='MEGA_STORE').first() or Store.objects.first()
        serializer.save(store=store)

    def destroy(self, request, *args, **kwargs):
        invoice = self.get_object()
        if invoice.paid_amount and invoice.paid_amount > Decimal('0.00'):
            return Response(
                {
                    'error': f'Cannot delete invoice {invoice.invoice_number} because ₹{invoice.paid_amount} has already been paid against it.'
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)

    def perform_update(self, serializer):
        from rest_framework.exceptions import ValidationError
        instance = self.get_object()
        new_total = serializer.validated_data.get('total_amount', instance.total_amount)
        if new_total is not None and new_total < (instance.paid_amount or Decimal('0.00')):
            raise ValidationError({'total_amount': f'Total bill amount cannot be less than already paid ₹{instance.paid_amount}.'})
        serializer.save()

    @action(detail=True, methods=['post'], url_path='record_payment')
    def record_payment(self, request, pk=None):
        """
        Record a payment against a distributor credit invoice (supports partial or full payment).
        """
        invoice_obj = self.get_object()
        from core.admin_views.accounting import _ensure_month_unlocked
        local_today = timezone.localtime(timezone.now()).date()
        _ensure_month_unlocked(invoice_obj.store, local_today.strftime('%Y-%m'), "record distributor payments")
        raw_amount = request.data.get('amount')
        payment_method = request.data.get('payment_method', 'BANK_TRANSFER')
        transaction_reference = str(request.data.get('transaction_reference', '') or '').strip()
        notes = str(request.data.get('notes', '') or '').strip()

        if raw_amount is None or str(raw_amount).strip() == '':
            return Response({'error': 'Payment amount is required.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            pay_amount = Decimal(str(raw_amount))
            if not pay_amount.is_finite() or pay_amount <= Decimal('0.00'):
                return Response({'error': 'Payment amount must be greater than 0.'}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            return Response({'error': 'Invalid payment amount.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            invoice = DistributorInvoice.objects.select_for_update().get(pk=invoice_obj.pk)
            if pay_amount > invoice.remaining_amount:
                return Response({
                    'error': f'Payment amount (₹{pay_amount}) cannot exceed remaining balance of ₹{invoice.remaining_amount}.'
                }, status=status.HTTP_400_BAD_REQUEST)

            invoice.paid_amount += pay_amount
            invoice.payment_method = payment_method
            if transaction_reference:
                invoice.transaction_reference = transaction_reference
            invoice.paid_at = timezone.now()
            invoice.paid_by = request.user
            if notes:
                invoice.notes = f"{invoice.notes}\nPayment of ₹{pay_amount}: {notes}".strip() if invoice.notes else notes
            invoice.save()

            if str(payment_method or '').upper() in ('CASH', 'CASH_DRAWER'):
                try:
                    from core.accounting_services.shifts import sync_distributor_payment_to_shift
                    sync_distributor_payment_to_shift(
                        invoice,
                        amount=pay_amount,
                        payment_method=payment_method,
                        user=request.user,
                        counter_name=str(request.data.get('counter_name') or '').strip() or None,
                    )
                except Exception:
                    pass

        return Response({
            'message': f'Payment of ₹{pay_amount} recorded successfully.',
            'invoice_id': invoice.id,
            'invoice_number': invoice.invoice_number,
            'total_amount': float(invoice.total_amount),
            'paid_amount': float(invoice.paid_amount),
            'remaining_amount': float(invoice.remaining_amount),
            'status': invoice.status
        })

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """
        Summary metrics for company distributor invoices / credit payables (IST-aware).
        """
        from datetime import timedelta
        today = timezone.localtime(timezone.now()).date()
        seven_days = today + timedelta(days=7)

        invoices = self.get_queryset()
        total_invoiced = invoices.aggregate(t=Sum('total_amount'))['t'] or Decimal('0.00')
        total_paid = invoices.aggregate(t=Sum('paid_amount'))['t'] or Decimal('0.00')
        total_payable = max(Decimal('0.00'), total_invoiced - total_paid)

        overdue_invoices = invoices.exclude(status='PAID').filter(due_date__lt=today)
        overdue_count = overdue_invoices.count()
        overdue_amount = overdue_invoices.aggregate(t=Sum(F('total_amount') - F('paid_amount')))['t'] or Decimal('0.00')

        due_soon_invoices = invoices.exclude(status='PAID').filter(due_date__gte=today, due_date__lte=seven_days)
        due_soon_count = due_soon_invoices.count()
        due_soon_amount = due_soon_invoices.aggregate(t=Sum(F('total_amount') - F('paid_amount')))['t'] or Decimal('0.00')

        return Response({
            'total_invoiced': float(total_invoiced),
            'total_paid': float(total_paid),
            'total_outstanding_payable': float(total_payable),
            'overdue_count': overdue_count,
            'overdue_amount': float(overdue_amount),
            'due_soon_count': due_soon_count,
            'due_soon_amount': float(due_soon_amount),
            'unpaid_count': invoices.exclude(status='PAID').count(),
        })


class CategoryCommissionSlabViewSet(viewsets.ModelViewSet):
    """
    CRUD on Category Commission Slabs.
    Public GET requires store_code (+ optional tenant) for an enabled Partner Portal.
    Authenticated staff requests are strictly scoped to the user's tenant.
    """
    queryset = CategoryCommissionSlab.objects.all().select_related('category').order_by('category__name')
    serializer_class = CategoryCommissionSlabSerializer

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [AllowAny()]
        return [IsManagerOrAdmin()]

    def get_queryset(self):
        qs = super().get_queryset()
        user = getattr(self.request, 'user', None)
        if user and user.is_authenticated and (
            getattr(user, 'is_staff', False)
            or getattr(user, 'is_superuser', False)
            or getattr(user, 'role', '') in ('ADMIN', 'CEO', 'MANAGER', 'ACCOUNTANT', 'INVENTORY_MANAGER', 'CATALOG_MANAGER')
        ):
            from core.utils.tenant_scope import get_request_tenant_id
            tid = get_request_tenant_id(self.request)
            if tid:
                qs = qs.filter(category__tenant_id=tid)
        else:
            from .partner_auth import resolve_partner_store
            store, err = resolve_partner_store(self.request, require_enabled=True, require_store=True)
            if err or not store:
                return CategoryCommissionSlab.objects.none()
            qs = qs.filter(category__tenant_id=store.tenant_id)
        active_only = self.request.query_params.get('active_only')
        if active_only in ['true', '1']:
            qs = qs.filter(is_active=True)
        search = self.request.query_params.get('search')
        if search:
            qs = qs.filter(category__name__icontains=search.strip())
        return qs


class PartnerCategoryAgreementViewSet(viewsets.ModelViewSet):
    """
    Partner-specific category override rates.
    Admin management only, strictly tenant-scoped.
    """
    queryset = PartnerCategoryAgreement.objects.all().select_related('vendor', 'category').order_by('vendor__name', 'category__name')
    serializer_class = PartnerCategoryAgreementSerializer
    permission_classes = [IsManagerOrAdmin]

    def get_queryset(self):
        from core.utils.tenant_scope import get_request_tenant_id
        qs = super().get_queryset()
        tid = get_request_tenant_id(self.request)
        if tid:
            qs = qs.filter(vendor__tenant_id=tid)
        vendor_id = self.request.query_params.get('vendor_id')
        if vendor_id:
            qs = qs.filter(vendor_id=vendor_id)
        category_id = self.request.query_params.get('category_id')
        if category_id:
            qs = qs.filter(category_id=category_id)
        return qs


class PartnerApplicationViewSet(viewsets.ModelViewSet):
    """
    Partner Onboarding Applications.
    Public can POST to apply (requires store_code with partner_portal_enabled=True) and GET /track.
    Admin/Manager can list, review, and approve applications within their tenant/store scope.
    """
    queryset = PartnerApplication.objects.all().select_related('store', 'converted_vendor').prefetch_related('selected_categories').order_by('-created_at')
    serializer_class = PartnerApplicationSerializer

    def get_permissions(self):
        if self.action in ['create', 'track']:
            return [AllowAny()]
        return [IsManagerOrAdmin()]

    def get_queryset(self):
        from core.utils.tenant_scope import filter_queryset_by_tenant
        from core.utils.stores import resolve_authorized_store_id
        qs = filter_queryset_by_tenant(super().get_queryset(), self.request)
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if not err and sid:
            qs = qs.filter(Q(store_id=sid) | Q(store__isnull=True))
        status_param = self.request.query_params.get('status')
        if status_param:
            qs = qs.filter(status=status_param.upper())
        search = self.request.query_params.get('search')
        if search:
            search = search.strip()
            qs = qs.filter(
                Q(business_name__icontains=search) |
                Q(owner_name__icontains=search) |
                Q(phone__icontains=search) |
                Q(application_number__icontains=search)
            )
        return qs

    def create(self, request, *args, **kwargs):
        from .partner_auth import resolve_partner_store
        store, err = resolve_partner_store(request, require_enabled=True, require_store=True)
        if err:
            return err
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(tenant=store.tenant, store=store)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @action(detail=False, methods=['get'], permission_classes=[AllowAny])
    def track(self, request):
        from .partner_auth import resolve_partner_store
        store, err = resolve_partner_store(request, require_enabled=False, require_store=True)
        if err:
            return err
        phone = (request.query_params.get('phone') or '').strip()
        app_no = (request.query_params.get('app_no') or '').strip()
        if not phone and not app_no:
            return Response({'error': 'Please provide phone or application number.'}, status=status.HTTP_400_BAD_REQUEST)

        lookup = Q(tenant_id=store.tenant_id)
        if phone:
            clean_phone = _clean_phone_10(phone)
            lookup &= _phone_variants_q(clean_phone)
        if app_no:
            lookup &= Q(application_number__iexact=app_no)

        app = PartnerApplication.objects.filter(lookup).select_related('store').first()
        if not app:
            return Response({'found': False, 'message': 'No application found with these details for this store.'}, status=status.HTTP_404_NOT_FOUND)

        brand = (app.store.pos_display_name or app.store.name) if app.store_id else (store.pos_display_name or store.name)
        return Response({
            'found': True,
            'application_number': app.application_number,
            'business_name': app.business_name,
            'owner_name': app.owner_name,
            'status': app.status,
            'city': app.city,
            'store_name': brand,
            'categories': list(app.selected_categories.values_list('name', flat=True)),
            'created_at': app.created_at.isoformat(),
            'admin_notes': app.admin_notes if app.status in ['APPROVED', 'REJECTED'] else f'Your application is under review by the {brand} procurement team.'
        })

    @action(detail=True, methods=['post'], permission_classes=[IsManagerOrAdmin])
    def approve(self, request, pk=None):
        app = self.get_object()
        if app.status == 'APPROVED' and app.converted_vendor:
            return Response({'message': 'Application is already approved.', 'vendor_id': app.converted_vendor.id})

        with transaction.atomic():
            vendor = Vendor.objects.filter(tenant=app.tenant, phone=app.phone).first()
            if not vendor:
                vendor = Vendor.objects.create(
                    tenant=app.tenant,
                    name=app.business_name,
                    phone=app.phone,
                    contact_person=app.owner_name,
                    email=app.email,
                    vendor_type='CONSIGNMENT_PARTNER',
                    address=app.address,
                    city=app.city,
                    bank_name=app.bank_name,
                    bank_account_number=app.bank_account_number,
                    bank_ifsc=app.bank_ifsc,
                    bank_account_holder=app.bank_account_holder,
                    upi_id=app.upi_id,
                    gstin=app.gstin,
                    default_commission_percentage=Decimal('10.00'),
                    is_active=True
                )
            else:
                vendor.vendor_type = 'CONSIGNMENT_PARTNER'
                if app.upi_id and not vendor.upi_id:
                    vendor.upi_id = app.upi_id
                vendor.save()

            for cat in app.selected_categories.filter(tenant=app.tenant):
                slab = CategoryCommissionSlab.objects.filter(
                    category=cat, category__tenant=app.tenant, is_active=True
                ).first()
                comm = slab.default_commission_percentage if slab else Decimal('10.00')
                PartnerCategoryAgreement.objects.get_or_create(
                    vendor=vendor,
                    category=cat,
                    defaults={'custom_commission_percentage': comm, 'is_active': True}
                )

            app.status = 'APPROVED'
            app.converted_vendor = vendor
            app.save()

        return Response({
            'message': f"Application {app.application_number} approved successfully. Consignment Partner '{vendor.name}' activated.",
            'vendor_id': vendor.id,
            'status': app.status
        })

    @action(detail=True, methods=['post'], permission_classes=[IsManagerOrAdmin])
    def reject(self, request, pk=None):
        app = self.get_object()
        notes = request.data.get('notes', 'Application not aligned with current category requirements.').strip()
        app.status = 'REJECTED'
        app.admin_notes = notes
        app.save()
        return Response({'message': 'Application rejected.', 'status': app.status})
