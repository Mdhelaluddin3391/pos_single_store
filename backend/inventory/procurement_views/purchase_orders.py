import base64
import io
import logging
from datetime import timedelta
from decimal import Decimal

import qrcode
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.models import Product
from core.permissions import IsEmployeeOrManager, IsManagerOrAdmin, IsInventoryOrAdmin, IsPickerOrWarehouse
from core.utils.stores import resolve_authorized_store_id, user_can_access_store
from inventory.models import Inventory, InboundLog, PurchaseOrder, PurchaseOrderItem, GoodsReceiptNote
from vendors.models import Vendor, resolve_effective_commission
from warehouse.models import Store

logger = logging.getLogger(__name__)


def to_decimal(val, default='0.00'):
    """Bulletproof decimal converter that never throws Decimal InvalidOperation on malformed/empty input."""
    if val is None or str(val).strip() == '':
        return Decimal(str(default))
    try:
        return Decimal(str(val).strip())
    except Exception:
        return Decimal(str(default))


def generate_po_number():
    """Generates unique PO number: PO-YYYYMM-XXXX"""
    now = timezone.now()
    prefix = f"PO-{now.strftime('%Y%m')}"
    latest = PurchaseOrder.objects.filter(po_number__startswith=prefix).order_by('-id').first()
    if latest:
        try:
            seq = int(latest.po_number.split('-')[-1]) + 1
        except Exception:
            seq = 1
    else:
        seq = 1
    return f"{prefix}-{seq:04d}"


def generate_grn_number():
    """Generates unique GRN number: GRN-YYYYMM-XXXX"""
    now = timezone.now()
    prefix = f"GRN-{now.strftime('%Y%m')}"
    latest = GoodsReceiptNote.objects.filter(grn_number__startswith=prefix).order_by('-id').first()
    if latest:
        try:
            seq = int(latest.grn_number.split('-')[-1]) + 1
        except Exception:
            seq = 1
    else:
        seq = 1
    return f"{prefix}-{seq:04d}"


def generate_po_qr_base64(po_number):
    """Generates crisp base64-encoded PNG QR code for the PO Number."""
    try:
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=4,
            border=1,
        )
        qr.add_data(str(po_number).strip())
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("utf-8")
    except Exception as e:
        logger.error(f"Failed to generate PO QR: {e}")
        return ""


class AutoReorderPOView(APIView):
    """
    Detects low stock items historically supplied by the vendor and suggests order quantities.
    GET /api/inventory/procurement/auto-po/?vendor_id=<id>&store_id=<id>
    """
    permission_classes = [IsInventoryOrAdmin]

    def get(self, request):
        vendor_id = request.query_params.get('vendor_id')
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err

        if not vendor_id:
            return Response({'error': 'vendor_id parameter is required'}, status=status.HTTP_400_BAD_REQUEST)

        vendor = get_object_or_404(Vendor, id=vendor_id)
        store = Store.objects.filter(id=store_id).first() if store_id else None

        # 1. Identify all products associated with this vendor:
        # a) Direct InboundLog history
        # b) Direct Inventory.vendor association
        # c) Vendor's supplied brands
        product_ids = set()
        
        inbound_pids = InboundLog.objects.filter(vendor=vendor).values_list('product_id', flat=True).distinct()
        product_ids.update(inbound_pids)

        inv_pids = Inventory.objects.filter(vendor=vendor).values_list('product_id', flat=True).distinct()
        product_ids.update(inv_pids)

        if vendor.supplied_brands.exists():
            brand_pids = Product.objects.filter(brand__in=vendor.supplied_brands.all()).values_list('id', flat=True)
            product_ids.update(brand_pids)

        if not product_ids:
            # Fallback to active catalog products if this is a general wholesaler
            product_ids = Product.objects.filter(is_active=True).values_list('id', flat=True)[:100]

        products = Product.objects.filter(id__in=product_ids, is_active=True).select_related('brand', 'category')

        # 2. Get current on_hand stock in this store
        stock_map = {}
        if store:
            stock_qs = (
                Inventory.objects.filter(store=store, product_id__in=product_ids)
                .values('product_id')
                .annotate(total_stock=Sum('on_hand'))
            )
            for row in stock_qs:
                stock_map[row['product_id']] = float(row['total_stock'] or 0)

        # 3. Get latest purchase price & MRP from InboundLogs / Batches
        latest_prices = {}
        inbound_logs = (
            InboundLog.objects.filter(product_id__in=product_ids)
            .order_by('product_id', '-timestamp')
            .distinct('product_id')
        )
        for log in inbound_logs:
            latest_prices[log.product_id] = {
                'cost_price': float(log.per_piece_price or 0.0),
                'mrp': float(log.mrp or 0.0)
            }

        # 4. Compute 14-day sales velocity
        fourteen_days_ago = timezone.now() - timedelta(days=14)
        from orders.models import OrderItem
        sales_qs = (
            OrderItem.objects.filter(
                product_id__in=product_ids,
                order__created_at__gte=fourteen_days_ago,
                order__status='DELIVERED'
            )
        )
        if store:
            sales_qs = sales_qs.filter(order__store=store)
        
        sales_map = {}
        for row in sales_qs.values('product_id').annotate(sold=Sum('quantity')):
            sales_map[row['product_id']] = float(row['sold'] or 0)

        # 5. Subtract stock already ordered on open Purchase Orders (prevents double-ordering in-transit goods!)
        open_po_qs = PurchaseOrderItem.objects.filter(
            product_id__in=product_ids,
            po__status__in=['DRAFT', 'CONFIRMED', 'DISPATCHED_WHATSAPP', 'PARTIALLY_RECEIVED'],
        )
        if store:
            open_po_qs = open_po_qs.filter(po__store=store)
        on_order_map = {}
        for row in open_po_qs.values('product_id').annotate(ord=Sum('quantity_ordered'), rec=Sum('quantity_received')):
            rem_ord = max(0.0, float(row['ord'] or 0) - float(row['rec'] or 0))
            on_order_map[row['product_id']] = rem_ord

        items_list = []
        for p in products:
            curr_stock = stock_map.get(p.id, 0.0)
            on_order = on_order_map.get(p.id, 0.0)
            effective_stock = curr_stock + on_order
            sold_14d = sales_map.get(p.id, 0.0)
            daily_velocity = round(sold_14d / 14.0, 2)
            
            # Days of Inventory (DOI)
            doi = round(effective_stock / daily_velocity, 1) if daily_velocity > 0 else (999 if effective_stock > 0 else 0)
            
            price_info = latest_prices.get(p.id, {})
            cost_price = price_info.get('cost_price') or float(p.mrp or 0) * 0.8
            printed_mrp = price_info.get('mrp') or float(p.mrp or 0)

            # Reorder threshold logic: Low stock if effective stock < 10 or DOI < 7 days
            is_low_stock = effective_stock <= 10.0 or doi <= 7.0

            # Suggested reorder qty: 10 days coverage minus (on_hand + already on open PO)
            target_stock = max(12.0, daily_velocity * 10.0)
            suggested_qty = max(0, int(round(target_stock - effective_stock)))
            if suggested_qty <= 0 and effective_stock <= 5:
                suggested_qty = 12 # minimum reorder batch

            items_list.append({
                'product_id': p.id,
                'name': p.name,
                'barcode': p.barcode or '',
                'sku': p.sku or '',
                'brand': p.brand.name if p.brand else 'General',
                'category': p.category.name if p.category else 'General',
                'current_stock': curr_stock,
                'on_order_qty': on_order,
                'daily_velocity': daily_velocity,
                'days_of_inventory': doi,
                'is_low_stock': is_low_stock,
                'last_cost_price': round(cost_price, 2),
                'mrp': round(printed_mrp, 2),
                'suggested_quantity': suggested_qty,
                'estimated_line_total': round(suggested_qty * cost_price, 2)
            })

        # Sort: Low stock items first, then by daily velocity desc
        items_list.sort(key=lambda x: (not x['is_low_stock'], -x['daily_velocity']))

        return Response({
            'success': True,
            'vendor': {
                'id': vendor.id,
                'name': vendor.name,
                'phone': vendor.phone,
                'gstin': vendor.gstin or '',
                'vendor_type': vendor.vendor_type,
            },
            'store': {
                'id': store.id if store else None,
                'name': store.name if store else 'Omnichannel',
            },
            'total_items_analyzed': len(items_list),
            'low_stock_count': sum(1 for it in items_list if it['is_low_stock']),
            'items': items_list
        })


class PurchaseOrderListCreateView(APIView):
    """
    List & Create Purchase Orders.
    GET /api/inventory/procurement/po/
    POST /api/inventory/procurement/po/
    """
    permission_classes = [IsInventoryOrAdmin]

    def get(self, request):
        qs = PurchaseOrder.objects.select_related('vendor', 'store', 'created_by').prefetch_related('items__product')
        
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        if store_id:
            qs = qs.filter(store_id=store_id)
        
        vendor_id = request.query_params.get('vendor_id')
        if vendor_id:
            qs = qs.filter(vendor_id=vendor_id)
            
        status_filter = request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter)

        search = request.query_params.get('search')
        if search:
            qs = qs.filter(Q(po_number__icontains=search) | Q(vendor__name__icontains=search))

        from django.db.models import Count
        qs = qs.annotate(items_count=Count('items')).select_related('vendor', 'store', 'created_by').prefetch_related('items')

        po_list = []
        for po in qs[:150]:
            all_items = list(po.items.all())
            po_list.append({
                'id': po.id,
                'po_number': po.po_number,
                'vendor_id': po.vendor_id,
                'vendor_name': po.vendor.name if po.vendor else '',
                'vendor_phone': po.vendor.phone if po.vendor else '',
                'vendor_type': po.vendor.vendor_type if po.vendor else '',
                'store_id': po.store_id,
                'store_name': po.store.name if po.store else '',
                'status': po.status,
                'expected_delivery_date': po.expected_delivery_date,
                'total_estimated_amount': float(po.total_estimated_amount),
                'items_count': len(all_items),
                'total_units_ordered': float(sum((it.quantity_ordered or 0) for it in all_items)),
                'total_units_received': float(sum((it.quantity_received or 0) for it in all_items)),
                'created_by_name': (po.created_by.name if po.created_by else '') or '',
                'notes': po.notes or '',
                'created_at': po.created_at,
            })

        return Response({'success': True, 'results': po_list})

    @transaction.atomic
    def post(self, request):
        data = request.data
        vendor_id = data.get('vendor_id')
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        items_data = data.get('items', [])

        if not vendor_id:
            return Response({'error': 'vendor_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        if not items_data:
            return Response({'error': 'At least one line item is required'}, status=status.HTTP_400_BAD_REQUEST)

        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Valid active store is required'}, status=status.HTTP_400_BAD_REQUEST)
        vendor_qs = Vendor.objects.filter(tenant_id=store.tenant_id) if store.tenant_id else Vendor.objects.all()
        vendor = get_object_or_404(vendor_qs, id=vendor_id)
        from core.utils.stores import tenant_has_mega_store
        if store.store_type != 'MEGA_STORE' and tenant_has_mega_store(store.tenant_id):
            return Response(
                {'error': 'Vendor Purchase Orders are centralized at the Mega Store Hub. Request inter-store replenishment instead.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        po_number = generate_po_number()
        total_estimated = Decimal('0.00')
        validated_items = []
        for item in items_data:
            product_id = item.get('product_id')
            qty = to_decimal(item.get('quantity_ordered', 0), default='0')
            unit_cost = to_decimal(item.get('estimated_unit_cost', 0), default='0.00')
            if not product_id:
                continue
            if qty <= 0:
                return Response({'error': 'Each purchase order line item must have quantity_ordered > 0.'}, status=status.HTTP_400_BAD_REQUEST)
            if unit_cost < 0:
                return Response({'error': 'estimated_unit_cost cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)
            product = get_object_or_404(Product, id=product_id)
            validated_items.append((product, qty, unit_cost))

        if not validated_items:
            return Response({'error': 'At least one valid product line item with quantity > 0 is required.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            po = PurchaseOrder.objects.create(
                po_number=po_number,
                store=store,
                vendor=vendor,
                status=data.get('status', 'CONFIRMED'),
                expected_delivery_date=data.get('expected_delivery_date') or None,
                notes=data.get('notes', ''),
                created_by=request.user
            )

            for product, qty, unit_cost in validated_items:
                PurchaseOrderItem.objects.create(
                    po=po,
                    product=product,
                    quantity_ordered=qty,
                    estimated_unit_cost=unit_cost
                )
                total_estimated += (qty * unit_cost)

            po.total_estimated_amount = total_estimated
            po.save(update_fields=['total_estimated_amount'])

        return Response({
            'success': True,
            'message': f'Purchase Order {po_number} created successfully',
            'id': po.id,
            'po_number': po.po_number,
            'total_estimated_amount': float(po.total_estimated_amount)
        }, status=status.HTTP_201_CREATED)


class PurchaseOrderDetailView(APIView):
    """
    Get or Update Single PO with full line items by ID or PO Number.
    GET /api/inventory/procurement/po/<id_or_number>/
    """
    permission_classes = [IsPickerOrWarehouse]

    def get(self, request, pk):
        if str(pk).isdigit():
            lookup = Q(id=int(pk))
        else:
            lookup = Q(po_number__iexact=str(pk).strip())
        po = get_object_or_404(
            PurchaseOrder.objects.select_related('vendor', 'store', 'created_by').prefetch_related('items__product__brand'),
            lookup
        )
        if po.store_id and not user_can_access_store(request.user, po.store_id):
            return Response({'error': 'Unauthorized for this store PO.'}, status=status.HTTP_403_FORBIDDEN)
        items = []
        for it in po.items.all():
            items.append({
                'id': it.id,
                'product_id': it.product_id,
                'product_name': it.product.name,
                'barcode': it.product.barcode or '',
                'sku': it.product.sku or '',
                'brand': it.product.brand.name if it.product.brand else '',
                'quantity_ordered': float(it.quantity_ordered),
                'quantity_received': float(it.quantity_received),
                'estimated_unit_cost': float(it.estimated_unit_cost),
                'line_total': float(it.quantity_ordered * it.estimated_unit_cost),
                'mrp': float(it.product.mrp or 0.0)
            })

        return Response({
            'success': True,
            'po': {
                'id': po.id,
                'po_number': po.po_number,
                'status': po.status,
                'vendor': {
                    'id': po.vendor.id,
                    'name': po.vendor.name,
                    'phone': po.vendor.phone,
                    'gstin': po.vendor.gstin or '',
                    'address': po.vendor.address or ''
                },
                'store': {
                    'id': po.store.id if po.store else None,
                    'name': po.store.name if po.store else '',
                    'address': po.store.address if po.store else '',
                    'gstin': po.store.gstin or '',
                    'pos_display_name': (getattr(po.store, 'pos_display_name', '') or getattr(po.store, 'name', '') or '') if po.store else ''
                },
                'expected_delivery_date': po.expected_delivery_date,
                'notes': po.notes or '',
                'total_estimated_amount': float(po.total_estimated_amount),
                'created_at': po.created_at,
                'items': items
            }
        })

    def get_permissions(self):
        if self.request.method == 'DELETE':
            return [IsManagerOrAdmin()]
        if self.request.method in ('PATCH', 'PUT', 'POST'):
            return [IsInventoryOrAdmin()]
        return [IsPickerOrWarehouse()]

    def patch(self, request, pk):
        if str(pk).isdigit():
            lookup = Q(id=int(pk))
        else:
            lookup = Q(po_number__iexact=str(pk).strip())
        po = get_object_or_404(PurchaseOrder, lookup)
        if po.store_id and not user_can_access_store(request.user, po.store_id):
            return Response({'error': 'Unauthorized for this store PO.'}, status=status.HTTP_403_FORBIDDEN)

        allowed_statuses = {'DRAFT', 'CONFIRMED', 'DISPATCHED_WHATSAPP', 'PARTIALLY_RECEIVED', 'COMPLETED', 'CANCELLED'}
        new_status = request.data.get('status')
        if new_status:
            st = str(new_status).strip().upper()
            if st not in allowed_statuses:
                return Response({'error': f'Invalid PO status: {st}'}, status=status.HTTP_400_BAD_REQUEST)
            if po.status in ('COMPLETED', 'CANCELLED') and st != po.status:
                return Response(
                    {'error': f'Purchase Order is already {po.status} and cannot transition to {st}.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if st == 'CANCELLED' and po.items.filter(quantity_received__gt=0).exists():
                return Response(
                    {'error': 'Cannot cancel a Purchase Order that already has received stock.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            po.status = st
        if 'notes' in request.data:
            po.notes = str(request.data.get('notes') or '').strip()
        if 'expected_delivery_date' in request.data:
            raw_d = request.data.get('expected_delivery_date')
            po.expected_delivery_date = raw_d if raw_d else None
        po.save()
        return Response({'success': True, 'id': po.id, 'po_number': po.po_number, 'status': po.status})

    def delete(self, request, pk):
        if str(pk).isdigit():
            lookup = Q(id=int(pk))
        else:
            lookup = Q(po_number__iexact=str(pk).strip())
        po = get_object_or_404(PurchaseOrder, lookup)
        if po.store_id and not user_can_access_store(request.user, po.store_id):
            return Response({'error': 'Unauthorized for this store PO.'}, status=status.HTTP_403_FORBIDDEN)
        if po.status not in ('DRAFT', 'CANCELLED'):
            return Response(
                {'error': 'Only DRAFT or CANCELLED Purchase Orders can be deleted. Cancel the PO first.'},
                status=status.HTTP_409_CONFLICT,
            )
        po.delete()
        return Response({'success': True, 'message': 'Purchase Order deleted.'})


class PurchaseOrderSendWhatsAppView(APIView):
    """
    Dispatch a formatted Purchase Order to the vendor/distributor strictly via
    the store's configured WhatsApp Business API (Settings -> WhatsApp API & Alerts).
    POST /api/inventory/procurement/po/<id_or_number>/send-whatsapp/
    """
    permission_classes = [IsInventoryOrAdmin]

    def post(self, request, pk):
        from core.whatsapp_service import send_whatsapp_message

        if str(pk).isdigit():
            lookup = Q(id=int(pk))
        else:
            lookup = Q(po_number__iexact=str(pk).strip())
        po = get_object_or_404(
            PurchaseOrder.objects.select_related('vendor', 'store').prefetch_related('items__product'),
            lookup,
        )
        if po.store_id and not user_can_access_store(request.user, po.store_id):
            return Response({'error': 'Unauthorized for this store PO.'}, status=status.HTTP_403_FORBIDDEN)

        items = list(po.items.all())
        store_name = (getattr(po.store, 'pos_display_name', '') or getattr(po.store, 'name', '') or 'Store') if po.store else 'Store'
        lines = [
            f"Purchase Order: {po.po_number}",
            f"From: {store_name}",
            f"To: {po.vendor.name if po.vendor else 'Supplier'}",
        ]
        if po.expected_delivery_date:
            lines.append(f"Expected Delivery: {po.expected_delivery_date}")
        lines.append("")
        lines.append("Items Requested:")
        for idx, it in enumerate(items[:25], start=1):
            unit = getattr(it.product, 'unit', '') or 'pcs'
            qty_val = float(it.quantity_ordered or 0)
            qty_str = f"{qty_val:g}"
            rate_str = f" @ Rs.{float(it.estimated_unit_cost):.2f}" if (it.estimated_unit_cost or 0) > 0 else ""
            lines.append(f"{idx}. {it.product.name} — {qty_str} {unit}{rate_str}")
        if len(items) > 25:
            lines.append(f"...and {len(items) - 25} more item(s)")
        lines.append("")
        if (po.total_estimated_amount or 0) > 0:
            lines.append(f"Est. Total: Rs.{float(po.total_estimated_amount):,.2f}")
        if po.notes:
            lines.append(f"Note: {po.notes}")
        po_text = "\n".join(lines)

        phone = (po.vendor.phone if po.vendor else '') or ''
        if not phone.strip():
            return Response(
                {'error': 'Vendor phone number is missing. Add phone in Vendors directory.', 'po_text': po_text},
                status=status.HTTP_400_BAD_REQUEST,
            )

        res = send_whatsapp_message(po.store, phone, po_text)
        if not res.get('success'):
            return Response(
                {
                    'success': False,
                    'error': res.get('error') or 'WhatsApp API dispatch failed. Check Settings -> WhatsApp API & Alerts.',
                    'po_text': po_text,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        po.status = 'DISPATCHED_WHATSAPP'
        po.save(update_fields=['status', 'updated_at'])
        return Response({
            'success': True,
            'message': f'PO {po.po_number} sent to {po.vendor.name} via WhatsApp API.',
            'status': po.status,
            'po_text': po_text,
        })


class LowStockByVendorView(APIView):
    """
    Fast store-scoped reorder radar grouping all low-stock & out-of-stock SKUs
    by their last supplier / distributor for 1-click PO creation.
    GET /api/inventory/procurement/low-stock-vendors/
    """
    permission_classes = [IsInventoryOrAdmin]

    def get(self, request):
        from catalog.models import StoreProduct
        from core.utils.inventory_preloader import build_preloaded_inventory_map

        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=store_id).first() if store_id else None
        if not store:
            return Response({'vendors': [], 'total_low_stock': 0, 'total_oos': 0})

        sp_list = list(
            StoreProduct.objects.filter(store=store)
            .select_related('product', 'product__brand', 'product__parent_product')
        )
        # Focus on discrete reorderable items (skip child pack variants to avoid double-ordering bulk stock)
        sp_list = [sp for sp in sp_list if sp.product and not sp.product.parent_product_id]
        preloaded = build_preloaded_inventory_map(sp_list, store)

        vendor_buckets = {}
        total_low = 0
        total_oos = 0
        for sp in sp_list:
            p = sp.product
            pd = preloaded.get(sp.id, {})
            qty = float(pd.get('available', 0) or 0)
            is_loose = bool(p.is_loose_item)
            threshold = 2.0 if (is_loose and str(p.unit or '').lower() in ('kg', 'l')) else 10.0
            if qty > threshold:
                continue
            if qty <= 0:
                total_oos += 1
            else:
                total_low += 1

            v_id = pd.get('vendor_id')
            v_key = str(v_id) if v_id else 'unassigned'
            v_name = pd.get('vendor_name') or 'Unassigned / Direct Purchase'
            if v_key == 'unassigned':
                v_name = 'Unassigned / Direct Purchase'

            bucket = vendor_buckets.setdefault(v_key, {
                'vendor_id': v_id,
                'vendor_name': v_name,
                'low_stock_count': 0,
                'oos_count': 0,
                'items': [],
            })
            if qty <= 0:
                bucket['oos_count'] += 1
            else:
                bucket['low_stock_count'] += 1

            suggested_qty = 25 if is_loose else 24
            unit_label = (p.unit or 'kg') if is_loose else ('pack' if (p.unit or '').lower() == 'pack' else 'pcs')
            cost = float(pd.get('cost_price', 0) or 0)
            bucket['items'].append({
                'product_id': p.id,
                'store_product_id': sp.id,
                'name': p.name,
                'barcode': p.barcode or p.sku or '',
                'brand_name': p.brand.name if p.brand else '',
                'current_stock': round(qty, 3),
                'stock_unit': unit_label,
                'suggested_qty': suggested_qty,
                'estimated_unit_cost': round(cost, 2),
                'mrp': float(p.mrp or 0),
                'status': 'OUT_OF_STOCK' if qty <= 0 else 'LOW_STOCK',
            })

        vendors_list = sorted(
            vendor_buckets.values(),
            key=lambda b: (0 if b['vendor_id'] else 1, -(b['oos_count'] + b['low_stock_count'])),
        )
        return Response({
            'store_id': store.id,
            'total_low_stock': total_low,
            'total_oos': total_oos,
            'vendors_count': sum(1 for v in vendors_list if v['vendor_id']),
            'vendors': vendors_list,
        })


class PurchaseOrderPdfHtmlView(APIView):
    """
    Returns clean printable HTML / PDF format for Purchase Order & Inbound Receiving Challan.
    Requires authenticated internal staff (via Bearer header or ?token= JWT) authorized for the PO store.
    All dynamic text is HTML-escaped to prevent Stored XSS.
    GET /api/inventory/procurement/po/<id_or_number>/pdf/
    """
    permission_classes = [AllowAny]

    def _authenticate_pdf_user(self, request):
        user = getattr(request, 'user', None)
        if user and getattr(user, 'is_authenticated', False):
            return user
        raw_token = request.query_params.get('token')
        if raw_token:
            try:
                from django.contrib.auth import get_user_model
                from django.core.cache import cache
                from rest_framework_simplejwt.tokens import AccessToken
                from users.authentication import REVOKED_BEFORE_KEY_PREFIX
                access = AccessToken(raw_token)
                UserModel = get_user_model()
                u = UserModel.objects.filter(id=access['user_id'], is_active=True).first()
                if not u:
                    return None
                revoked_before = cache.get(f'{REVOKED_BEFORE_KEY_PREFIX}{u.id}')
                if revoked_before is not None and int(access.get('iat') or 0) <= int(revoked_before):
                    return None
                return u
            except Exception:
                return None
        return None

    def get(self, request, pk):
        from django.utils.html import escape
        from core.utils.stores import user_can_access_store

        user = self._authenticate_pdf_user(request)
        if not user or not getattr(user, 'is_active', False):
            return Response({'error': 'Authentication required to view Purchase Order PDF.'}, status=status.HTTP_401_UNAUTHORIZED)
        if getattr(user, 'role', '') not in ('ADMIN', 'CEO', 'MANAGER', 'EMPLOYEE', 'CASHIER') and not getattr(user, 'is_staff', False) and not getattr(user, 'is_superuser', False):
            return Response({'error': 'Staff access required.'}, status=status.HTTP_403_FORBIDDEN)

        if str(pk).isdigit():
            lookup = Q(id=int(pk))
        else:
            lookup = Q(po_number__iexact=str(pk).strip())
        po = get_object_or_404(PurchaseOrder.objects.select_related('vendor', 'store'), lookup)
        if po.store_id and not user_can_access_store(user, po.store_id):
            return Response({'error': 'Unauthorized for this store PO.'}, status=status.HTTP_403_FORBIDDEN)

        items = po.items.select_related('product', 'product__brand', 'product__category').all()
        store = po.store

        is_consignment = bool(getattr(po.vendor, 'vendor_type', '') == 'CONSIGNMENT_PARTNER')
        total_units = sum(int(it.quantity_ordered) for it in items)
        total_skus = len(items)

        qr_img_src = generate_po_qr_base64(po.po_number)

        rows_html = ""
        if is_consignment:
            table_col_3 = "Category & Commission Slab"
            for idx, it in enumerate(items, 1):
                comm_pct, rule_name = resolve_effective_commission(po.vendor, it.product, getattr(it.product, 'category', None))
                cat_title = escape(it.product.category.name if (it.product and it.product.category) else 'General Category')
                prod_name = escape(it.product.name if it.product else 'Item')
                prod_bc = escape((it.product.barcode or 'N/A') if it.product else 'N/A')
                rows_html += f"""
                <tr>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center;">{idx}</td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0;">
                        <div style="font-weight: 700; color: #0f172a;">{prod_name}</div>
                        <div style="font-family: monospace; font-size: 11px; color: #64748b; margin-top: 2px;">Barcode: {prod_bc}</div>
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center;">
                        <div style="font-weight: 700; color: #4338ca; font-size: 12px;">{cat_title}</div>
                        <div style="font-size: 10px; color: #6366f1; font-weight: 800; margin-top: 1px;">{comm_pct:.1f}% Commission ({escape(str(rule_name))})</div>
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; font-weight: 800; font-size: 14px; color: #1e1b4b;">
                        {int(it.quantity_ordered)} units
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; background: #faf5ff;">
                        <div style="border: 1px dashed #a5b4fc; padding: 6px; border-radius: 4px; font-family: monospace; color: #6366f1; min-width: 60px; font-size: 11px;">[ &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; ]</div>
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; background: #faf5ff;">
                        <div style="border: 1px dashed #a5b4fc; padding: 6px; border-radius: 4px; font-family: monospace; color: #6366f1; min-width: 75px; font-size: 11px;">[ &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; ]</div>
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; background: #faf5ff;">
                        <div style="border: 1px dashed #a5b4fc; padding: 6px; border-radius: 4px; font-family: monospace; color: #6366f1; min-width: 75px; font-size: 11px;">[ &nbsp;&nbsp; / &nbsp;&nbsp; ]</div>
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; background: #f0fdf4;">
                        <div style="border: 1px dashed #86efac; padding: 6px; border-radius: 4px; font-family: monospace; color: #15803d; min-width: 50px; font-size: 11px;">[ PASS ]</div>
                    </td>
                </tr>
                """
        else:
            table_col_3 = "Printed MRP"
            for idx, it in enumerate(items, 1):
                mrp_val = getattr(it.product, 'mrp', Decimal('0.00'))
                prod_name = escape(it.product.name if it.product else 'Item')
                prod_bc = escape((it.product.barcode or 'N/A') if it.product else 'N/A')
                rows_html += f"""
                <tr>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center;">{idx}</td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0;">
                        <div style="font-weight: 700; color: #0f172a;">{prod_name}</div>
                        <div style="font-family: monospace; font-size: 11px; color: #64748b; margin-top: 2px;">Barcode: {prod_bc}</div>
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; font-family: monospace; font-weight: 600; color: #475569;">
                        Rs. {mrp_val:.2f}
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; font-weight: 800; font-size: 14px; color: #1e1b4b;">
                        {int(it.quantity_ordered)} units
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; background: #faf5ff;">
                        <div style="border: 1px dashed #a5b4fc; padding: 6px; border-radius: 4px; font-family: monospace; color: #6366f1; min-width: 60px; font-size: 11px;">[ &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; ]</div>
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; background: #faf5ff;">
                        <div style="border: 1px dashed #a5b4fc; padding: 6px; border-radius: 4px; font-family: monospace; color: #6366f1; min-width: 75px; font-size: 11px;">[ &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; ]</div>
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; background: #faf5ff;">
                        <div style="border: 1px dashed #a5b4fc; padding: 6px; border-radius: 4px; font-family: monospace; color: #6366f1; min-width: 75px; font-size: 11px;">[ &nbsp;&nbsp; / &nbsp;&nbsp; ]</div>
                    </td>
                    <td style="padding: 10px; border-bottom: 1px solid #e2e8f0; text-align: center; background: #f0fdf4;">
                        <div style="border: 1px dashed #86efac; padding: 6px; border-radius: 4px; font-family: monospace; color: #15803d; min-width: 50px; font-size: 11px;">[ PASS ]</div>
                    </td>
                </tr>
                """

        facility_label = "MEGA STORE" if getattr(store, 'store_type', '') == 'MEGA_STORE' else ("SUPER STORE" if getattr(store, 'store_type', '') in ('SUPER_STORE', 'RETAIL_STORE') else "DARK STORE")
        title_text = "CONSIGNMENT STOCK RECEIVING NOTE" if is_consignment else f"{facility_label} INBOUND RECEIVING NOTE"
        badge_text = "CONSIGNMENT PARTNER | ZERO UPFRONT DEBT" if is_consignment else "DISTRIBUTOR DELIVERY TALLY SHEET"
        doc_subtitle = "Non-Commercial Consignment Stock Intake & Quality Check" if is_consignment else "Official Gate Receiving & Physical Tally Sheet"

        safe_po_number = escape(str(po.po_number))
        safe_store_name = escape(store.name if store else 'Store')
        safe_store_addr = escape(store.address if store and store.address else '')
        safe_store_gstin = escape(store.gstin if store and store.gstin else 'URP')
        safe_vendor_name = escape(po.vendor.name if po.vendor else '')
        safe_vendor_phone = escape(po.vendor.phone if po.vendor else '')
        safe_vendor_gstin = escape(po.vendor.gstin if po.vendor and po.vendor.gstin else 'Unregistered')
        safe_vendor_addr = escape(po.vendor.address if po.vendor and po.vendor.address else 'Standard Route')
        safe_expected_due = escape(str(po.expected_delivery_date or 'Immediate Dispatch'))
        safe_notes = escape(po.notes or 'Please ensure printed packaging matches agreed MRP.')

        if is_consignment:
            summary_html = f"""
            <div class="total-box" style="display: flex; justify-content: space-between; align-items: center; background: #f8fafc; padding: 14px 18px; border-radius: 10px; border: 1px solid #e2e8f0; margin-top: 22px;">
                <div>
                    <span style="font-size: 12px; color: #64748b; font-weight: 700;">TOTAL CONSIGNMENT INTAKE:</span>
                    <span style="font-size: 16px; font-weight: 900; color: #1e1b4b; margin-left: 8px;">{total_units} Units ({total_skus} SKUs)</span>
                </div>
                <div>
                    <span style="font-size: 12px; color: #64748b; font-weight: 700;">STORE UPFRONT LIABILITY:</span>
                    <span style="font-size: 16px; font-weight: 900; color: #059669; margin-left: 8px;">Rs. 0.00 (Custody Deposit)</span>
                </div>
            </div>
            """
            terms_html = """
            Consignment Terms: All items are inwarded on consignment custody basis under the ExiDash Partner Program.
            Title remains with the partner until sold to the end consumer. Platform charges agreed category commission upon consumer fulfillment.
            Zero accounts payable debt is generated on inward. Payout is credited to partner's registered bank/UPI upon order dispatch.
            """
        else:
            summary_html = f"""
            <div class="total-box" style="display: flex; justify-content: space-between; align-items: center; background: #f8fafc; padding: 14px 18px; border-radius: 10px; border: 1px solid #e2e8f0; margin-top: 22px;">
                <div>
                    <span style="font-size: 12px; color: #64748b; font-weight: 700;">TOTAL SKUs TO INWARD:</span>
                    <span style="font-size: 16px; font-weight: 900; color: #1e1b4b; margin-left: 8px;">{total_skus} SKUs</span>
                </div>
                <div>
                    <span style="font-size: 12px; color: #64748b; font-weight: 700;">TOTAL ORDERED QUANTITY:</span>
                    <span style="font-size: 16px; font-weight: 900; color: #4338ca; margin-left: 8px;">{total_units} Units</span>
                </div>
            </div>
            """
            terms_html = """
            Dock Inward Verification Note: This receiving note is used exclusively for warehouse gate count and physical tallying of batches and expiries.
            Agreed commercial purchase rates remain confidential on dock slips. Accounts Payable will reconcile and issue commercial payment against official invoice and verified dock GRN.
            """

        html_content = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <title>{escape(title_text)} {safe_po_number}</title>
            <style>
                body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #1e293b; padding: 25px; margin: 0; background: #f8fafc; }}
                .po-card {{ max-width: 900px; margin: auto; border: 1px solid #cbd5e1; border-radius: 14px; padding: 28px; background: #fff; box-shadow: 0 4px 12px rgba(0,0,0,0.03); }}
                .header {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #4f46e5; padding-bottom: 18px; margin-bottom: 22px; }}
                .title {{ font-size: 24px; font-weight: 900; color: #1e1b4b; letter-spacing: -0.5px; margin: 0; }}
                .badge {{ background: #e0e7ff; color: #3730a3; padding: 4px 12px; border-radius: 20px; font-size: 11px; font-weight: 800; text-transform: uppercase; }}
                .meta-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 24px; margin-bottom: 24px; font-size: 13px; }}
                table {{ width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 10px; }}
                th {{ background: #f1f5f9; padding: 10px 8px; text-align: left; font-weight: 800; border-bottom: 2px solid #cbd5e1; color: #334155; font-size: 11px; text-transform: uppercase; }}
                .footer {{ margin-top: 35px; border-top: 1px dashed #cbd5e1; padding-top: 15px; font-size: 11px; color: #64748b; text-align: center; }}
                @media print {{
                    body {{ padding: 0; background: #fff; }}
                    .po-card {{ border: none; box-shadow: none; padding: 15px; }}
                    .no-print {{ display: none !important; }}
                }}
            </style>
        </head>
        <body>
            <div class="no-print" style="max-width: 900px; margin: 0 auto 15px; display: flex; justify-content: space-between; align-items: center;">
                <button onclick="window.print()" style="padding: 9px 18px; background: #4f46e5; color: white; border: none; border-radius: 8px; font-weight: bold; cursor: pointer;">Print / Save as PDF</button>
                <span style="font-size: 12px; color: #64748b;">{escape(doc_subtitle)}</span>
            </div>
            <div class="po-card">
                <div class="header">
                    <div>
                        <div class="title">{escape(title_text)}</div>
                        <div style="font-size: 15px; font-weight: 800; color: #4f46e5; margin-top: 4px;">{safe_store_name}</div>
                        <div style="font-size: 11px; color: #64748b; margin-top: 2px;">{safe_store_addr} | GSTIN: {safe_store_gstin}</div>
                        <div style="font-size: 11px; color: #059669; font-weight: 700; margin-top: 2px;">Receiving Facility: Gate Inward Dock</div>
                    </div>
                    <div style="display: flex; align-items: center; gap: 16px; text-align: right;">
                        <div style="text-align: center; border: 1.5px dashed #4f46e5; padding: 6px; border-radius: 10px; background: #faf5ff;">
                            <img src="{qr_img_src}" alt="PO QR Code" style="width: 82px; height: 82px; display: block;" />
                            <div style="font-size: 8px; font-weight: 900; color: #4338ca; margin-top: 3px; font-family: monospace; letter-spacing: 0.5px;">SCAN AT DOCK</div>
                        </div>
                        <div>
                            <span class="badge">{escape(badge_text)}</span>
                            <div style="font-size: 16px; font-weight: 900; margin-top: 6px; font-family: monospace; color: #0f172a;">{safe_po_number}</div>
                            <div style="font-size: 12px; color: #64748b; margin-top: 2px;">Date: {po.created_at.strftime('%d-%b-%Y')}</div>
                        </div>
                    </div>
                </div>

                <div class="meta-grid">
                    <div style="background: #f8fafc; padding: 14px; border-radius: 10px; border: 1px solid #e2e8f0;">
                        <div style="font-size: 11px; text-transform: uppercase; color: #64748b; font-weight: 800; margin-bottom: 4px;">Supplier / Partner:</div>
                        <div style="font-size: 15px; font-weight: 800; color: #0f172a;">{safe_vendor_name}</div>
                        <div style="margin-top: 3px;">Phone / WhatsApp: <strong>+91 {safe_vendor_phone}</strong></div>
                        <div>Model: <strong>{'Consignment Partner (Marketplace)' if is_consignment else 'Company Distributor'}</strong></div>
                        <div>GSTIN: <strong>{safe_vendor_gstin}</strong></div>
                        <div>Address: {safe_vendor_addr}</div>
                    </div>
                    <div style="background: #f8fafc; padding: 14px; border-radius: 10px; border: 1px solid #e2e8f0; text-align: right;">
                        <div style="font-size: 11px; text-transform: uppercase; color: #64748b; font-weight: 800; margin-bottom: 4px;">Delivery & Logistics:</div>
                        <div>Expected Due: <strong>{safe_expected_due}</strong></div>
                        <div>Receiving Dock: <strong>Gate Inward Section</strong></div>
                        <div>Instructions: <em>{safe_notes}</em></div>
                    </div>
                </div>

                <table>
                    <thead>
                        <tr>
                            <th style="width: 30px; text-align: center;">#</th>
                            <th>Item Description & Barcode</th>
                            <th style="text-align: center;">{table_col_3}</th>
                            <th style="text-align: center;">Ordered Qty</th>
                            <th style="text-align: center; background: #eef2ff; color: #3730a3;">Supplied Qty</th>
                            <th style="text-align: center; background: #eef2ff; color: #3730a3;">Batch Number</th>
                            <th style="text-align: center; background: #eef2ff; color: #3730a3;">MFD / Expiry</th>
                            <th style="text-align: center; background: #eef2ff; color: #3730a3;">Dock QC</th>
                        </tr>
                    </thead>
                    <tbody>
                        {rows_html}
                    </tbody>
                </table>

                {summary_html}

                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 30px; margin-top: 36px; padding-top: 20px; border-top: 1px solid #e2e8f0;">
                    <div style="border: 1px dashed #cbd5e1; border-radius: 8px; padding: 14px; text-align: center; background: #fdfdfd;">
                        <div style="font-size: 10px; text-transform: uppercase; color: #64748b; font-weight: 800;">Supplier Dispatch Confirmation</div>
                        <div style="height: 40px;"></div>
                        <div style="border-top: 1px solid #94a3b8; font-size: 11px; font-weight: 800; padding-top: 4px; color: #334155;">Authorized Stamp & Signature</div>
                    </div>
                    <div style="border: 1px dashed #cbd5e1; border-radius: 8px; padding: 14px; text-align: center; background: #fdfdfd;">
                        <div style="font-size: 10px; text-transform: uppercase; color: #64748b; font-weight: 800;">Store Gate Inward Receiver</div>
                        <div style="height: 40px;"></div>
                        <div style="border-top: 1px solid #94a3b8; font-size: 11px; font-weight: 800; padding-top: 4px; color: #334155;">Verified & Received by / Date</div>
                    </div>
                </div>

                <div class="footer">
                    {terms_html.strip()}
                </div>
            </div>
        </body>
        </html>
        """
        response = HttpResponse(html_content, content_type='text/html')
        response.xframe_options_exempt = True
        return response
