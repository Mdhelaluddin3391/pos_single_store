import logging
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.models import Product
from core.permissions import IsStaffOrAdmin
from core.utils.stores import (
    get_user_allowed_store_ids,
    is_global_admin,
    resolve_authorized_store_id,
    user_can_access_store,
)
from inventory.models import (
    Inventory,
    InventoryBatch,
    StockMovement,
    InboundLog,
    PurchaseOrder,
    GoodsReceiptNote,
    GRNItem,
    TransferBox,
)
from inventory.services import get_or_create_damaged_bin, get_or_create_default_floor_bin
from vendors.models import DistributorInvoice, Vendor
from warehouse.models import Bin, Store

logger = logging.getLogger(__name__)

from .purchase_orders import generate_grn_number, to_decimal


class DockInwardReceivingView(APIView):
    """
    Stage 1: Dock Gate Inward Receiving (GRN).
    Logs the distributor's physical invoice # and total bill amount.
    Allows adjusting printed Batch MRP, Purchase Price, MFD, and Expiry Date.
    CRITICAL: Stock is held in STAGED status and is NOT live for customer app or POS yet!
    POST /api/inventory/procurement/receive-dock/
    """
    permission_classes = [IsStaffOrAdmin]

    @transaction.atomic
    def post(self, request):
        import uuid
        data = request.data
        vendor_id = data.get('vendor_id')
        store_id, err_resp = resolve_authorized_store_id(request, raw_store_id=data.get('store_id'))
        if err_resp:
            return err_resp
        po_id = data.get('po_id')
        distributor_invoice_num = str(data.get('distributor_invoice_number', '')).strip()
        distributor_bill_amt = to_decimal(data.get('distributor_bill_amount', '0.00'), default='0.00')
        if distributor_bill_amt < Decimal('0.00'):
            return Response({'error': 'Distributor bill amount cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            credit_days = max(0, int(data.get('credit_period_days') if data.get('credit_period_days') not in [None, ''] else 15))
        except (TypeError, ValueError):
            credit_days = 15
        items_data = data.get('items', [])

        store = get_object_or_404(Store, id=store_id)
        tenant_id = getattr(store, 'tenant_id', None)

        # Resolve Vendor (tenant-scoped; graceful fallback to default "Self" vendor if not supplied)
        is_self_purchase = False
        vendor_base = Vendor.objects.filter(tenant_id=tenant_id) if tenant_id else Vendor.objects.all()
        if not vendor_id or str(vendor_id).strip().lower() in ['null', 'none', '', '0', 'self']:
            is_self_purchase = True
            vendor = vendor_base.filter(
                Q(name__iexact='Self') | Q(vendor_type='WHOLESALER_STOCKIST') | Q(name__icontains='Direct Wholesale') | Q(name__icontains='Self')
            ).first()
            if not vendor:
                vendor = Vendor.objects.create(
                    tenant=store.tenant,
                    name="Self",
                    phone="9999900000",
                    vendor_type="WHOLESALER_STOCKIST",
                    credit_period_days=0,
                    default_commission_percentage=Decimal('0.00'),
                    is_active=True
                )
        else:
            try:
                vendor = vendor_base.get(id=int(vendor_id))
            except (Vendor.DoesNotExist, ValueError):
                vendor = vendor_base.filter(name__icontains=str(vendor_id).strip()).first()
                if not vendor:
                    return Response({'error': f'Vendor with ID/Name "{vendor_id}" not found'}, status=status.HTTP_404_NOT_FOUND)

        if vendor.vendor_type in ['WHOLESALER_STOCKIST', 'LOCAL_PRODUCE']:
            is_self_purchase = True

        if is_self_purchase and 'credit_period_days' not in data:
            credit_days = 0

        # Auto-generate distributor invoice number if not provided (e.g. cash memo from mandi)
        explicit_invoice_num = bool(distributor_invoice_num)
        if not distributor_invoice_num:
            prefix = "CASH-MEMO" if is_self_purchase else "DOCK"
            distributor_invoice_num = f"{prefix}-{timezone.now().strftime('%y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"

        if not items_data:
            return Response({'error': 'At least one item must be received'}, status=status.HTTP_400_BAD_REQUEST)

        # Duplicate supplier invoice guard (prevents accidental double-inwarding the same bill!)
        allow_dup_inv = str(data.get('allow_duplicate_invoice', '')).lower() in ('true', '1', 'yes')
        if explicit_invoice_num and not allow_dup_inv:
            if DistributorInvoice.objects.filter(vendor=vendor, store=store, invoice_number__iexact=distributor_invoice_num).exists():
                return Response(
                    {'error': f'Duplicate supplier invoice "{distributor_invoice_num}" already exists for {vendor.name} in this store.'},
                    status=status.HTTP_409_CONFLICT,
                )

        from core.utils.stores import tenant_has_mega_store
        if (
            store.store_type != 'MEGA_STORE'
            and vendor.vendor_type == 'COMPANY_DISTRIBUTOR'
            and tenant_has_mega_store(store.tenant_id)
        ):
            return Response(
                {'error': 'Company Distributor invoices must be received at the Mega Store Hub and dispatched to Dark Stores via Transfer Boxes.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        po = None
        if po_id:
            po = PurchaseOrder.objects.select_for_update().filter(id=po_id, store=store).first()
            if not po:
                return Response({'error': 'Purchase order not found for this store.'}, status=status.HTTP_404_NOT_FOUND)

        grn_number = generate_grn_number()
        due_date = timezone.now().date() + timedelta(days=credit_days)

        grn = GoodsReceiptNote.objects.create(
            grn_number=grn_number,
            po=po,
            store=store,
            vendor=vendor,
            distributor_invoice_number=distributor_invoice_num,
            distributor_bill_amount=distributor_bill_amt,
            credit_period_days=credit_days,
            due_date=due_date,
            status='STAGED_PENDING_PUTAWAY',
            received_by=request.user,
            notes=data.get('notes', '')
        )

        total_line_cost = Decimal('0.00')
        total_damaged_units = Decimal('0.000')
        processed_count = 0

        for idx, item in enumerate(items_data, start=1):
            product_id = item.get('product_id')
            raw_qty = to_decimal(item.get('received_quantity', 0), default='0')
            damaged_qty = to_decimal(item.get('damaged_quantity', 0), default='0')
            total_arrived = to_decimal(item.get('total_quantity', 0), default='0')
            if raw_qty < 0 or damaged_qty < 0 or total_arrived < 0:
                transaction.set_rollback(True)
                return Response({'error': 'Received and damaged quantities cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)

            if total_arrived <= 0:
                total_arrived = raw_qty + damaged_qty
            if damaged_qty > total_arrived:
                damaged_qty = total_arrived

            good_qty = max(Decimal('0'), total_arrived - damaged_qty)
            batch_num = str(item.get('batch_number', '')).strip() or f"B-{timezone.now().strftime('%y%m%d%H%M%S')}-{idx}-{uuid.uuid4().hex[:3].upper()}"
            batch_mrp = to_decimal(item.get('mrp', 0.0), default='0.00')
            cost_price = to_decimal(item.get('purchase_price', 0.0), default='0.00')
            if batch_mrp < 0 or cost_price < 0:
                transaction.set_rollback(True)
                return Response({'error': 'Batch MRP and purchase price cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)

            product = get_object_or_404(Product, id=product_id)
            orig_product = product
            orig_good_qty = good_qty

            # Auto-route loose commodity child variant -> master bulk commodity with weight scaling
            if getattr(product, 'parent_product_id', None) and (getattr(product.parent_product, 'is_loose_item', False) or getattr(product, 'is_loose_item', False)):
                from inventory.services import get_product_weight_ratio
                ratio, parent_prod = get_product_weight_ratio(product)
                if parent_prod:
                    product = parent_prod
                    if ratio > Decimal('0.000') and ratio != Decimal('1.000'):
                        good_qty = (good_qty * ratio).quantize(Decimal('0.001'))
                        damaged_qty = (damaged_qty * ratio).quantize(Decimal('0.001'))
                        total_arrived = good_qty + damaged_qty
                        if batch_mrp > Decimal('0.00'):
                            batch_mrp = (batch_mrp / ratio).quantize(Decimal('0.01'))
                        if cost_price > Decimal('0.00'):
                            cost_price = (cost_price / ratio).quantize(Decimal('0.01'))

            if good_qty <= 0 and damaged_qty <= 0:
                continue

            processed_count += 1
            total_damaged_units += damaged_qty

            # Robust date parsing (supports DD-MM-YYYY, YYYY-MM-DD, Indian formats) & shelf life calculation
            from core.utils.dates import parse_indian_date
            from inventory.services import calculate_expiry_from_mfg, get_or_create_damaged_bin

            exp_date_raw = item.get('expiry_date')
            mfg_date_raw = item.get('manufacture_date')

            exp_date = None
            if exp_date_raw and str(exp_date_raw).strip():
                parsed_exp = parse_indian_date(str(exp_date_raw).strip())
                exp_date = parsed_exp if parsed_exp else None

            mfg_date = None
            if mfg_date_raw and str(mfg_date_raw).strip():
                parsed_mfg = parse_indian_date(str(mfg_date_raw).strip())
                mfg_date = parsed_mfg if parsed_mfg else None

            if not exp_date and mfg_date and getattr(product, 'shelf_life_value', None):
                calc = calculate_expiry_from_mfg(mfg_date, product.shelf_life_value, product.shelf_life_unit)
                if calc:
                    exp_date = calc

            allow_expired = str(data.get('allow_expired', '')).lower() in ('true', '1', 'yes')
            if exp_date and exp_date < timezone.localdate() and not allow_expired:
                transaction.set_rollback(True)
                return Response(
                    {'error': f'Cannot receive already-expired stock for "{product.name}" (Expiry {exp_date}).'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            is_consignment = bool(getattr(vendor, 'vendor_type', '') == 'CONSIGNMENT_PARTNER')
            if is_consignment:
                cost_price = Decimal('0.00')
                item_cost_pending = False
            else:
                item_cost_pending = bool(item.get('cost_pending')) or (cost_price <= Decimal('0.00'))

            raw_b_sp = item.get('selling_price')
            batch_sp = to_decimal(raw_b_sp, default='0.00') if raw_b_sp not in (None, '') else None
            if batch_sp is not None and batch_sp <= Decimal('0.00'):
                batch_sp = None
            if batch_sp is not None:
                from core.permissions import can_user_edit_selling_price
                if not can_user_edit_selling_price(request.user, store=store):
                    transaction.set_rollback(True)
                    return Response(
                        {'error': 'Only Admin, CEO, or Store Manager can set a custom batch selling price.'},
                        status=status.HTTP_403_FORBIDDEN,
                    )
            if batch_sp is not None and batch_mrp > Decimal('0.00') and batch_sp > batch_mrp:
                transaction.set_rollback(True)
                return Response(
                    {'error': f'Batch selling price (₹{batch_sp}) cannot exceed batch MRP (₹{batch_mrp}) for "{product.name}".'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # 1. Create / Update InventoryBatch record cleanly without cross-product collision
            batch = InventoryBatch.objects.filter(batch_number=batch_num).first()
            if batch and batch.product_id != product.id:
                batch_num = f"{batch_num[:75]}-P{product.id}-{uuid.uuid4().hex[:4].upper()}"
                batch = None
            if not batch:
                batch = InventoryBatch.objects.create(
                    product=product,
                    vendor=vendor,
                    batch_number=batch_num[:100],
                    mrp=batch_mrp,
                    selling_price=batch_sp,
                    purchase_price=cost_price,
                    cost_pending=item_cost_pending,
                    manufacture_date=mfg_date,
                    expiry_date=exp_date
                )
            else:
                update_b_fields = []
                if batch_mrp > 0 and batch.mrp != batch_mrp:
                    batch.mrp = batch_mrp
                    update_b_fields.append('mrp')
                if batch_sp is not None and batch.selling_price != batch_sp:
                    batch.selling_price = batch_sp
                    update_b_fields.append('selling_price')
                if cost_price > 0 and batch.purchase_price != cost_price:
                    # Weighted-average batch cost across existing on-hand units + newly arrived units
                    from django.db.models import Sum as _Sum
                    existing_qty = Inventory.objects.filter(batch=batch, on_hand__gt=0).aggregate(s=_Sum('on_hand'))['s'] or Decimal('0.000')
                    if existing_qty > Decimal('0.000') and (batch.purchase_price or Decimal('0.00')) > Decimal('0.00') and good_qty > Decimal('0.000'):
                        w_cost = ((existing_qty * batch.purchase_price) + (good_qty * cost_price)) / (existing_qty + good_qty)
                        batch.purchase_price = w_cost.quantize(Decimal('0.01'))
                    else:
                        batch.purchase_price = cost_price
                    batch.cost_pending = False
                    update_b_fields.extend(['purchase_price', 'cost_pending'])
                if exp_date and batch.expiry_date != exp_date:
                    batch.expiry_date = exp_date
                    update_b_fields.append('expiry_date')
                if mfg_date and batch.manufacture_date != mfg_date:
                    batch.manufacture_date = mfg_date
                    update_b_fields.append('manufacture_date')
                if update_b_fields:
                    batch.save(update_fields=update_b_fields)

            # 2. Create GRN Item for sound/good quantity (staged in dock, putaway_quantity=0)
            if good_qty > 0:
                auto_live_no_bin = not getattr(store, 'bin_tracking_enabled', True)
                floor_bin = get_or_create_default_floor_bin(store) if auto_live_no_bin else None
                grn_item_obj = GRNItem.objects.create(
                    grn=grn,
                    product=product,
                    batch_number=batch.batch_number,
                    mrp=batch_mrp,
                    selling_price=batch_sp,
                    purchase_price=cost_price,
                    cost_pending=item_cost_pending,
                    manufacture_date=mfg_date,
                    expiry_date=exp_date,
                    received_quantity=good_qty,
                    putaway_quantity=good_qty if auto_live_no_bin else Decimal('0.000'),
                    target_bin=floor_bin if auto_live_no_bin else None,
                    putaway_by=request.user if auto_live_no_bin else None,
                    putaway_at=timezone.now() if auto_live_no_bin else None,
                    is_putaway_completed=auto_live_no_bin,
                    batch=batch
                )
                if auto_live_no_bin and floor_bin:
                    floor_inv = Inventory.objects.select_for_update().filter(
                        store=store,
                        product=product,
                        batch=batch,
                        bin=floor_bin,
                    ).first()
                    if not floor_inv:
                        floor_inv = Inventory.objects.create(
                            store=store,
                            product=product,
                            batch=batch,
                            bin=floor_bin,
                            vendor=vendor,
                            on_hand=Decimal('0.000'),
                            reserved=Decimal('0.000'),
                            quarantined=Decimal('0.000'),
                        )
                    floor_inv.on_hand = (floor_inv.on_hand or Decimal('0.000')) + good_qty
                    floor_inv.save(update_fields=['on_hand'])
                    # Ensure StoreProduct exists & is active for immediate POS billing + log InboundLog for valuation parity
                    from catalog.models import StoreProduct
                    sp_obj, sp_created = StoreProduct.objects.get_or_create(
                        store=store,
                        product=product,
                        defaults={
                            'price': batch_sp or batch_mrp or product.mrp or Decimal('0.00'),
                            'purchase_price': cost_price,
                            'is_active': bool(product.sku_status in ('LIVE', 'POS_ONLY') and product.is_active),
                            'expiry_date': exp_date,
                        },
                    )
                    if not sp_created:
                        sp_upd = []
                        if cost_price > Decimal('0.00') and sp_obj.purchase_price != cost_price:
                            sp_obj.purchase_price = cost_price
                            sp_upd.append('purchase_price')
                        if batch_sp is not None and sp_obj.price != batch_sp:
                            sp_obj.price = batch_sp
                            sp_upd.append('price')
                        if exp_date and (not sp_obj.expiry_date or exp_date < sp_obj.expiry_date):
                            sp_obj.expiry_date = exp_date
                            sp_upd.append('expiry_date')
                        if sp_upd:
                            sp_obj.save(update_fields=sp_upd)
                    InboundLog.objects.create(
                        store=store,
                        product=product,
                        vendor=vendor,
                        batch=batch,
                        bin_location=floor_bin,
                        quantity=good_qty,
                        per_piece_price=cost_price,
                        total_price=(good_qty * cost_price).quantize(Decimal('0.01')),
                        mrp=batch_mrp or product.mrp or Decimal('0.00'),
                        distributor_invoice_number=distributor_invoice_num,
                        received_by=request.user,
                    )
                    StockMovement.objects.create(
                        inventory=floor_inv,
                        movement_type='INBOUND',
                        quantity=good_qty,
                        reference_id=f'Auto-Live Direct Floor Receiving -> Bin {floor_bin.barcode} (GRN {grn_number})',
                        performed_by=request.user,
                    )

            # 3. Immediately quarantine damaged units into Dedicated Damaged Bin
            if damaged_qty > 0:
                dmg_bin = get_or_create_damaged_bin(store)
                dmg_inv = Inventory.objects.select_for_update().filter(
                    store=store,
                    product=product,
                    batch=batch,
                    bin=dmg_bin,
                ).first()
                if not dmg_inv:
                    dmg_inv = Inventory.objects.create(
                        store=store,
                        product=product,
                        batch=batch,
                        bin=dmg_bin,
                        vendor=vendor,
                        on_hand=Decimal('0.000'),
                        reserved=Decimal('0.000'),
                        quarantined=Decimal('0.000')
                    )
                dmg_inv.on_hand = (dmg_inv.on_hand or Decimal('0.000')) + damaged_qty
                dmg_inv.quarantined = (dmg_inv.quarantined or Decimal('0.000')) + damaged_qty
                dmg_inv.save(update_fields=['on_hand', 'quarantined'])

                StockMovement.objects.create(
                    inventory=dmg_inv,
                    movement_type='DAMAGE',
                    quantity=damaged_qty,
                    reference_id=f"Dock Inward Damaged Quarantined -> Bin {dmg_bin.barcode} (GRN {grn_number})",
                    performed_by=request.user
                )

            total_line_cost += (total_arrived * cost_price)

            # Update PO item received quantity if linked (with over-receipt guard)
            if po:
                po_item = po.items.filter(product__in=[orig_product, product]).first()
                if po_item:
                    po_credit_qty = good_qty if po_item.product_id == product.id else orig_good_qty
                    new_rec = (po_item.quantity_received or Decimal('0.000')) + po_credit_qty
                    allow_over = str(data.get('allow_over_receipt', '')).lower() in ('true', '1', 'yes')
                    if not allow_over and po_item.quantity_ordered > 0 and new_rec > (po_item.quantity_ordered * Decimal('1.25')):
                        transaction.set_rollback(True)
                        return Response(
                            {'error': f'Over-receipt blocked for "{product.name}": receiving {new_rec:g} exceeds 125% of PO qty ({po_item.quantity_ordered:g}).'},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    po_item.quantity_received = new_rec
                    po_item.save(update_fields=['quantity_received'])

        if processed_count == 0:
            transaction.set_rollback(True)
            return Response({'error': 'At least one item with positive quantity is required.'}, status=status.HTTP_400_BAD_REQUEST)

        no_bin_mode = not getattr(store, 'bin_tracking_enabled', True)
        if grn.items.exists() and not grn.items.filter(is_putaway_completed=False).exists():
            grn.status = 'PUTAWAY_COMPLETED'
            grn.save(update_fields=['status'])
        elif not grn.items.exists():
            grn.status = 'PUTAWAY_COMPLETED'
            grn.save(update_fields=['status'])

        # 3. Create or update DistributorInvoice in Financial Accounts Payable (ONLY for credit distributors/wholesalers)
        is_consignment = bool(getattr(vendor, 'vendor_type', '') == 'CONSIGNMENT_PARTNER')
        if not is_consignment:
            invoice_total = distributor_bill_amt if distributor_bill_amt > 0 else total_line_cost
            if invoice_total > Decimal('0.00'):
                if is_self_purchase and credit_days == 0:
                    DistributorInvoice.objects.create(
                        vendor=vendor,
                        store=store,
                        invoice_number=distributor_invoice_num,
                        invoice_date=timezone.now().date(),
                        credit_period_days=0,
                        due_date=timezone.now().date(),
                        total_amount=invoice_total,
                        paid_amount=invoice_total,
                        status='PAID',
                        payment_method='CASH',
                        paid_at=timezone.now(),
                        paid_by=request.user,
                        notes=f"Spot cash purchase logged from Dock Receiving {grn_number}"
                    )
                else:
                    DistributorInvoice.objects.create(
                        vendor=vendor,
                        store=store,
                        invoice_number=distributor_invoice_num,
                        invoice_date=timezone.now().date(),
                        credit_period_days=credit_days,
                        due_date=due_date,
                        total_amount=invoice_total,
                        paid_amount=Decimal('0.00'),
                        status='UNPAID',
                        notes=f"Auto-logged from Dock Receiving {grn_number} for PO {po.po_number if po else 'Direct'}"
                    )

        if po:
            all_received = all(it.quantity_received >= it.quantity_ordered for it in po.items.all())
            po.status = 'COMPLETED' if all_received else 'PARTIALLY_RECEIVED'
            po.save(update_fields=['status'])

        dmg_bin_barcode = None
        if total_damaged_units > 0:
            dmg_bin_barcode = get_or_create_damaged_bin(store).barcode

        return Response({
            'success': True,
            'message': (
                f'Receiving {grn_number} completed. Stock is LIVE immediately (no bin scan required).'
                if no_bin_mode else
                f'Dock Receiving {grn_number} created successfully. Stock is Staged and pending Put-Away.'
            ),
            'grn_id': grn.id,
            'grn_number': grn.grn_number,
            'distributor_invoice_number': distributor_invoice_num,
            'total_items_received': processed_count,
            'damaged_units': float(total_damaged_units),
            'damaged_bin': dmg_bin_barcode,
            'auto_live': no_bin_mode,
            'status': grn.status,
            'note': (
                'Bin tracking is disabled for this store — received stock was auto-assigned to the main store floor and is immediately sellable.'
                if no_bin_mode else
                'Stock is currently at Receiving Dock. It will become LIVE in Customer App and POS once Put-Away is completed.'
            )
        }, status=status.HTTP_201_CREATED)


class PutAwayQueueView(APIView):
    """
    Stage 2: Lists items in Staging Area waiting to be put away on shelf bins.
    GET /api/inventory/procurement/putaway-queue/?store_id=<id>
    """
    permission_classes = [IsStaffOrAdmin]

    def get(self, request):
        store_id, err_resp = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err_resp:
            return err_resp

        qs = (
            GRNItem.objects.filter(is_putaway_completed=False)
            .select_related('grn', 'product', 'batch', 'grn__store', 'grn__vendor')
            .order_by('-created_at')
        )
        if store_id:
            qs = qs.filter(grn__store_id=store_id)
        elif not is_global_admin(request.user):
            allowed_ids = get_user_allowed_store_ids(request.user)
            qs = qs.filter(grn__store_id__in=allowed_ids)

        grn_items = list(qs)
        queue = []
        # Preload suggested bins scoped strictly per (store_id, product_id)
        store_prod_pairs = {(it.grn.store_id, it.product_id) for it in grn_items if it.grn_id}
        product_ids = list({pid for _, pid in store_prod_pairs})
        queue_store_ids = list({sid for sid, _ in store_prod_pairs if sid})
        inv_map = {}
        if product_ids and queue_store_ids:
            inv_records = (
                Inventory.objects.filter(store_id__in=queue_store_ids, product_id__in=product_ids, bin__isnull=False)
                .exclude(bin__shelf__rack__zone__code__iexact='DMG')
                .select_related('bin')
                .order_by('store_id', 'product_id', '-on_hand')
            )
            for inv in inv_records:
                key = (inv.store_id, inv.product_id)
                if key not in inv_map and inv.bin:
                    inv_map[key] = {
                        'id': inv.bin.id,
                        'barcode': inv.bin.barcode
                    }

            default_bin_by_store = {}
            for sid, pid in store_prod_pairs:
                key = (sid, pid)
                if key not in inv_map and sid:
                    last_log = (
                        InboundLog.objects.filter(store_id=sid, product_id=pid, bin_location__isnull=False)
                        .exclude(bin_location__shelf__rack__zone__code__iexact='DMG')
                        .select_related('bin_location')
                        .order_by('-id')
                        .first()
                    )
                    if last_log and last_log.bin_location:
                        inv_map[key] = {
                            'id': last_log.bin_location.id,
                            'barcode': last_log.bin_location.barcode
                        }
                    else:
                        if sid not in default_bin_by_store:
                            default_bin_by_store[sid] = (
                                Bin.objects.filter(shelf__rack__zone__store_id=sid)
                                .exclude(shelf__rack__zone__code__iexact='DMG')
                                .first()
                            )
                        default_b = default_bin_by_store[sid]
                        if default_b:
                            inv_map[key] = {
                                'id': default_b.id,
                                'barcode': default_b.barcode
                            }

        for it in grn_items:
            rem = float(it.remaining_to_putaway)
            if rem <= 0:
                continue

            suggested_bin = inv_map.get((it.grn.store_id, it.product_id))

            img_url = None
            if it.product.image_primary:
                try:
                    img_url = it.product.image_primary.url
                except Exception:
                    pass
            elif getattr(it.product, 'effective_image', None):
                try:
                    eff = it.product.effective_image
                    img_url = eff.url if eff else None
                except Exception:
                    pass

            queue.append({
                'grn_item_id': it.id,
                'grn_id': it.grn_id,
                'grn_number': it.grn.grn_number,
                'store_id': it.grn.store_id,
                'store_name': it.grn.store.name if it.grn.store else '',
                'distributor_bill_number': it.grn.distributor_invoice_number,
                'vendor_name': it.grn.vendor.name,
                'vendor_type': getattr(it.grn.vendor, 'vendor_type', 'COMPANY_DISTRIBUTOR'),
                'is_consignment': bool(getattr(it.grn.vendor, 'vendor_type', '') == 'CONSIGNMENT_PARTNER'),
                'product_id': it.product_id,
                'product_name': it.product.name,
                'product_sku': it.product.sku or '',
                'product_barcode': it.product.barcode or '',
                'product_image': img_url,
                'batch_number': it.batch_number,
                'mrp': float(it.mrp),
                'purchase_price': float(it.purchase_price),
                'expiry_date': it.expiry_date,
                'received_quantity': float(it.received_quantity),
                'putaway_quantity': float(it.putaway_quantity),
                'remaining_quantity': rem,
                'suggested_bin': suggested_bin,
                'received_at': it.created_at
            })

        return Response({
            'success': True,
            'total_pending_items': len(queue),
            'queue': queue
        })


class ExecutePutAwayView(APIView):
    """
    Stage 2 Execution: Worker scans product and scans target shelf bin.
    Stock moves from Staging to physical Shelf Bin.
    NOW AND ONLY NOW does the stock become LIVE in Customer App and Store POS!
    POST /api/inventory/procurement/execute-putaway/
    """
    permission_classes = [IsStaffOrAdmin]

    @transaction.atomic
    def post(self, request):
        data = request.data
        grn_item_id = data.get('grn_item_id')
        bin_barcode = str(data.get('bin_barcode', '')).strip()
        bin_id = data.get('bin_id')
        qty = to_decimal(data.get('quantity', 0), default='0')

        if not grn_item_id:
            return Response({'error': 'grn_item_id is required'}, status=status.HTTP_400_BAD_REQUEST)

        grn_item = get_object_or_404(
            GRNItem.objects.select_for_update(of=('self',)).select_related('grn', 'product', 'batch', 'grn__store', 'grn__vendor'),
            id=grn_item_id
        )
        store = grn_item.grn.store
        if not user_can_access_store(request.user, store.id):
            return Response({'error': 'You do not have permission for this store.'}, status=status.HTTP_403_FORBIDDEN)

        # Resolve Bin (excluding DMG quarantine bins in shelf fallback)
        target_bin = None
        if bin_barcode:
            target_bin = Bin.resolve_from_barcode(store, bin_barcode)
            if not target_bin:
                shelf_q = Q(shelf__shelf_code__iexact=bin_barcode)
                if bin_barcode.isdigit():
                    shelf_q |= Q(bin_number=int(bin_barcode))
                target_bin = (
                    Bin.objects.filter(shelf__rack__zone__store=store)
                    .exclude(shelf__rack__zone__code__iexact='DMG')
                    .filter(shelf_q)
                    .first()
                )
        elif bin_id:
            target_bin = Bin.objects.filter(id=bin_id, shelf__rack__zone__store=store).first()

        if not target_bin and not getattr(store, 'bin_tracking_enabled', True):
            target_bin = get_or_create_default_floor_bin(store)

        if not target_bin:
            return Response({'error': f'Invalid shelf bin: "{bin_barcode or bin_id}". Please scan a valid shelf bin barcode.'}, status=status.HTTP_400_BAD_REQUEST)

        if getattr(target_bin.shelf.rack.zone, 'code', '').upper() == 'DMG' or 'DMG' in (target_bin.barcode or '').upper():
            return Response({'error': f'Cannot put away sound sellable stock into Damaged Quarantine Bin "{target_bin.barcode}". Please scan an active shelf bin (e.g. STR-A-1-A-1).'}, status=status.HTTP_400_BAD_REQUEST)

        remaining = grn_item.remaining_to_putaway
        if qty < Decimal('0.000'):
            return Response({'error': 'Put-away quantity cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)
        if qty == Decimal('0.000'):
            qty = remaining
        if qty <= Decimal('0.000'):
            return Response({'error': 'No remaining quantity staged for put-away.'}, status=status.HTTP_400_BAD_REQUEST)

        if qty > remaining:
            return Response({'error': f'Quantity ({qty}) cannot exceed remaining staged quantity ({remaining})'}, status=status.HTTP_400_BAD_REQUEST)

        # 1. Lock and Update/Create Inventory row with the assigned Shelf Bin
        inv = Inventory.objects.select_for_update().filter(
            store=store,
            product=grn_item.product,
            batch=grn_item.batch,
            bin=target_bin,
        ).first()
        if not inv:
            inv = Inventory.objects.create(
                store=store,
                product=grn_item.product,
                batch=grn_item.batch,
                bin=target_bin,
                vendor=grn_item.grn.vendor,
                on_hand=Decimal('0.000'),
                reserved=Decimal('0.000'),
                quarantined=Decimal('0.000'),
            )
        elif not inv.vendor and grn_item.grn.vendor:
            inv.vendor = grn_item.grn.vendor
            inv.save(update_fields=['vendor'])

        inv.on_hand = (inv.on_hand or Decimal('0.000')) + qty
        inv.save(update_fields=['on_hand'])

        # Ensure StoreProduct exists; inherit Mega Store central pricing for transfer boxes, preserve discounts on vendor GRNs
        from catalog.models import StoreProduct
        from core.utils.dates import parse_indian_date

        box_code = ''
        transfer_source_sp = None
        bill_ref = str(grn_item.grn.distributor_invoice_number or '').strip()
        if bill_ref.upper().startswith('BOX-'):
            box_code = bill_ref[4:].strip()
            tb = TransferBox.objects.filter(box_barcode=box_code).select_related('transfer__source_store').first()
            if tb and tb.transfer and tb.transfer.source_store_id:
                transfer_source_sp = StoreProduct.objects.filter(
                    store_id=tb.transfer.source_store_id,
                    product=grn_item.product
                ).first()

        initial_price = grn_item.mrp if grn_item.mrp > Decimal('0.00') else grn_item.product.mrp
        initial_discount = ''
        if transfer_source_sp and transfer_source_sp.price and transfer_source_sp.price > Decimal('0.00'):
            if grn_item.mrp <= Decimal('0.00') or transfer_source_sp.price <= grn_item.mrp:
                initial_price = transfer_source_sp.price
                initial_discount = transfer_source_sp.discount or ''

        store_prod, created_sp = StoreProduct.objects.get_or_create(
            store=store,
            product=grn_item.product,
            defaults={
                'is_active': bool(grn_item.product.sku_status in ('LIVE', 'POS_ONLY') and grn_item.product.is_active),
                'price': initial_price,
                'discount': initial_discount,
            }
        )
        sp_update_fields = []
        today_date = timezone.now().date()
        if grn_item.expiry_date:
            existing_exp = store_prod.expiry_date
            if isinstance(existing_exp, str):
                existing_exp = parse_indian_date(existing_exp)
            if not existing_exp or existing_exp < today_date or grn_item.expiry_date < existing_exp:
                store_prod.expiry_date = grn_item.expiry_date
                sp_update_fields.append('expiry_date')

        if not created_sp:
            if transfer_source_sp and transfer_source_sp.price and transfer_source_sp.price > Decimal('0.00'):
                target_sp_price = transfer_source_sp.price
                if grn_item.mrp > Decimal('0.00') and target_sp_price > grn_item.mrp:
                    target_sp_price = grn_item.mrp
                if store_prod.price != target_sp_price:
                    store_prod.price = target_sp_price
                    sp_update_fields.append('price')
                if transfer_source_sp.discount != store_prod.discount:
                    store_prod.discount = transfer_source_sp.discount or ''
                    sp_update_fields.append('discount')
            elif not store_prod.price or store_prod.price <= Decimal('0.00'):
                fallback_price = grn_item.mrp if grn_item.mrp > Decimal('0.00') else Decimal(str(grn_item.product.mrp or '0.00'))
                if fallback_price > Decimal('0.00'):
                    store_prod.price = fallback_price
                    sp_update_fields.append('price')
            elif grn_item.mrp > Decimal('0.00') and store_prod.price > grn_item.mrp:
                store_prod.price = grn_item.mrp
                sp_update_fields.append('price')

        if not store_prod.is_active and grn_item.product.sku_status in ('LIVE', 'POS_ONLY') and grn_item.product.is_active:
            store_prod.is_active = True
            sp_update_fields.append('is_active')
        if sp_update_fields:
            store_prod.save(update_fields=sp_update_fields)

        if grn_item.product.variants.exists():
            from catalog.pricing_services import propagate_parent_store_price_to_variants
            propagate_parent_store_price_to_variants(store_prod)
            if grn_item.expiry_date:
                for v in grn_item.product.variants.all():
                    v_sp = StoreProduct.objects.filter(store=store, product=v).first()
                    if v_sp and (not v_sp.expiry_date or v_sp.expiry_date < today_date):
                        v_sp.expiry_date = grn_item.expiry_date
                        v_sp.save(update_fields=['expiry_date'])

        # 2. Record StockMovement of type 'PUTAWAY'
        StockMovement.objects.create(
            inventory=inv,
            movement_type='PUTAWAY',
            quantity=qty,
            reference_id=f"{grn_item.grn.grn_number} -> {target_bin.barcode}",
            performed_by=request.user
        )

        # 3. Record InboundLog
        InboundLog.objects.create(
            store=store,
            product=grn_item.product,
            vendor=grn_item.grn.vendor,
            quantity=qty,
            total_price=qty * grn_item.purchase_price,
            per_piece_price=grn_item.purchase_price,
            mrp=grn_item.mrp,
            manufacture_date=grn_item.manufacture_date,
            expiry_date=grn_item.expiry_date,
            bin_location=target_bin,
            performed_by=request.user
        )

        # 4. Update GRN Item putaway counts
        grn_item.putaway_quantity = (grn_item.putaway_quantity or Decimal('0.000')) + qty
        grn_item.target_bin = target_bin
        grn_item.putaway_by = request.user
        grn_item.putaway_at = timezone.now()

        if grn_item.putaway_quantity >= grn_item.received_quantity:
            grn_item.is_putaway_completed = True

        grn_item.save(update_fields=['putaway_quantity', 'target_bin', 'putaway_by', 'putaway_at', 'is_putaway_completed'])

        # 5. Check if all items in GRN are completed (and advance TransferBox status if applicable)
        grn = grn_item.grn
        all_done = not grn.items.filter(is_putaway_completed=False).exists()
        if all_done:
            grn.status = 'PUTAWAY_COMPLETED'
            if box_code:
                TransferBox.objects.filter(box_barcode=box_code, status='RECEIVED_DOCK').update(status='PUTAWAY_COMPLETED')
        else:
            grn.status = 'PARTIALLY_PUTAWAY'
        grn.save(update_fields=['status'])

        return Response({
            'success': True,
            'message': f'Successfully put away {qty} units into Bin {target_bin.barcode}. Stock is now LIVE and sellable!',
            'product_name': grn_item.product.name,
            'bin': target_bin.barcode,
            'quantity_putaway': float(qty),
            'remaining_to_putaway': float(grn_item.remaining_to_putaway),
            'is_item_completed': grn_item.is_putaway_completed,
            'grn_status': grn.status
        })


class CancelStagedGRNItemView(APIView):
    """
    Cancel / void a staged GRN item that was received at the dock by mistake
    and has not yet been placed on shelf bins (putaway_quantity == 0).
    POST /api/inventory/procurement/cancel-staged-grn-item/
    Payload: { "grn_item_id": 123, "reason": "Received by mistake" }
    """
    permission_classes = [IsStaffOrAdmin]

    def post(self, request):
        grn_item_id = request.data.get('grn_item_id')
        reason = request.data.get('reason', 'Received by mistake / Accidental dock entry')

        if not grn_item_id:
            return Response({'error': 'grn_item_id is required'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            grn_item = get_object_or_404(
                GRNItem.objects.select_for_update(of=('self',)).select_related('grn', 'grn__po', 'grn__store', 'product', 'batch'),
                id=grn_item_id
            )
            if grn_item.grn and grn_item.grn.store_id and not user_can_access_store(request.user, grn_item.grn.store_id):
                return Response({'error': 'You do not have permission for this store.'}, status=status.HTTP_403_FORBIDDEN)

            if grn_item.is_putaway_completed or grn_item.putaway_quantity > Decimal('0.000'):
                return Response({
                    'error': f'Cannot cancel: {grn_item.putaway_quantity} units have already been placed on shelves. Please perform an inventory cycle count adjustment instead.'
                }, status=status.HTTP_400_BAD_REQUEST)

            grn = grn_item.grn
            product_name = grn_item.product.name
            batch = grn_item.batch
            received_qty = grn_item.received_quantity
            item_line_value = (received_qty or Decimal('0.000')) * (grn_item.purchase_price or Decimal('0.00'))

            # Revert PO quantity received if linked (supports loose variants matched to parent PO item)
            if grn.po:
                from inventory.services import get_product_weight_ratio
                po_item = grn.po.items.filter(product=grn_item.product).first()
                po_revert_qty = received_qty
                if not po_item and getattr(grn_item.product, 'parent_product_id', None):
                    po_item = grn.po.items.filter(product_id=grn_item.product.parent_product_id).first()
                    if po_item:
                        ratio, _ = get_product_weight_ratio(grn_item.product)
                        po_revert_qty = (received_qty * ratio).quantize(Decimal('0.001'))
                if po_item:
                    po_item.quantity_received = max(Decimal('0.000'), (po_item.quantity_received or Decimal('0.000')) - po_revert_qty)
                    po_item.save(update_fields=['quantity_received'])
                    all_received = all(it.quantity_received >= it.quantity_ordered for it in grn.po.items.all())
                    any_received = any(it.quantity_received > Decimal('0.000') for it in grn.po.items.all())
                    if all_received and grn.po.items.exists():
                        grn.po.status = 'COMPLETED'
                    elif any_received:
                        grn.po.status = 'PARTIALLY_RECEIVED'
                    else:
                        grn.po.status = 'CONFIRMED'
                    grn.po.save(update_fields=['status'])

            # Delete the staged GRNItem
            grn_item.delete()

            # Clean up the InventoryBatch if no inventory records or other GRN items exist for it
            if batch:
                has_inv = Inventory.objects.filter(batch=batch).exists()
                has_other_grn_items = GRNItem.objects.filter(batch=batch).exists()
                if not has_inv and not has_other_grn_items:
                    batch.delete()

            # If no items remain in the GRN, delete/void the GRN and its auto-created DistributorInvoice
            remaining_items_count = grn.items.count()
            if remaining_items_count == 0:
                if grn.distributor_invoice_number:
                    DistributorInvoice.objects.filter(
                        store=grn.store,
                        invoice_number=grn.distributor_invoice_number,
                        notes__icontains=grn.grn_number
                    ).delete()
                grn.delete()
                grn_deleted = True
            else:
                if grn.distributor_invoice_number and item_line_value > Decimal('0.00'):
                    inv_qs = DistributorInvoice.objects.filter(
                        store=grn.store,
                        invoice_number=grn.distributor_invoice_number,
                        notes__icontains=grn.grn_number,
                    )
                    for d_inv in inv_qs:
                        d_inv.total_amount = max(Decimal('0.00'), (d_inv.total_amount or Decimal('0.00')) - item_line_value)
                        if d_inv.status == 'PAID':
                            d_inv.paid_amount = min(d_inv.paid_amount, d_inv.total_amount)
                            d_inv.save(update_fields=['total_amount', 'paid_amount'])
                        else:
                            d_inv.save(update_fields=['total_amount'])
                all_done = not grn.items.filter(is_putaway_completed=False).exists()
                any_done = grn.items.filter(putaway_quantity__gt=Decimal('0.000')).exists()
                if all_done:
                    grn.status = 'PUTAWAY_COMPLETED'
                elif any_done:
                    grn.status = 'PARTIALLY_PUTAWAY'
                else:
                    grn.status = 'STAGED_PENDING_PUTAWAY'
                grn.save(update_fields=['status'])
                grn_deleted = False

        return Response({
            'success': True,
            'message': f'Staged receiving for "{product_name}" removed successfully. Stock was not placed on shelf.',
            'grn_deleted': grn_deleted
        })


class QuarantineStagedGRNItemView(APIView):
    """
    Quarantines damaged or expired units discovered during Put-Away before bin placement.
    Moves the units to the store's DMG Quarantine Bin and removes them from sellable putaway queue.
    POST /api/inventory/procurement/quarantine-staged-grn-item/
    Payload: { "grn_item_id": 123, "quantity": 2, "reason": "EXPIRED" | "DAMAGED" }
    """
    permission_classes = [IsStaffOrAdmin]

    def post(self, request):
        grn_item_id = request.data.get('grn_item_id')
        qty = to_decimal(request.data.get('quantity', 0), default='0')
        reason = str(request.data.get('reason') or 'DAMAGED').strip().upper()
        if reason not in ['DAMAGED', 'EXPIRED', 'SHORT']:
            reason = 'DAMAGED'

        if not grn_item_id:
            return Response({'error': 'grn_item_id is required'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            grn_item = get_object_or_404(
                GRNItem.objects.select_for_update(of=('self',)).select_related('grn', 'grn__store', 'grn__vendor', 'product', 'batch'),
                id=grn_item_id
            )
            store = grn_item.grn.store
            if store and not user_can_access_store(request.user, store.id):
                return Response({'error': 'You do not have permission for this store.'}, status=status.HTTP_403_FORBIDDEN)

            remaining = grn_item.remaining_to_putaway
            if remaining <= Decimal('0.000'):
                return Response({'error': 'No remaining quantity staged on this GRN item.'}, status=status.HTTP_400_BAD_REQUEST)
            if qty <= Decimal('0.000'):
                qty = remaining
            if qty > remaining:
                return Response({'error': f'Quantity ({qty}) exceeds remaining staged quantity ({remaining}).'}, status=status.HTTP_400_BAD_REQUEST)

            dmg_bin = get_or_create_damaged_bin(store)
            dmg_inv = Inventory.objects.select_for_update().filter(
                store=store,
                product=grn_item.product,
                batch=grn_item.batch,
                bin=dmg_bin,
            ).first()
            if not dmg_inv:
                dmg_inv = Inventory.objects.create(
                    store=store,
                    product=grn_item.product,
                    batch=grn_item.batch,
                    bin=dmg_bin,
                    vendor=grn_item.grn.vendor,
                    on_hand=Decimal('0.000'),
                    reserved=Decimal('0.000'),
                    quarantined=Decimal('0.000'),
                )
            dmg_inv.on_hand = (dmg_inv.on_hand or Decimal('0.000')) + qty
            dmg_inv.quarantined = (dmg_inv.quarantined or Decimal('0.000')) + qty
            dmg_inv.save(update_fields=['on_hand', 'quarantined'])

            StockMovement.objects.create(
                inventory=dmg_inv,
                movement_type='DAMAGE',
                quantity=qty,
                reference_id=f"PUTAWAY_{reason}_GRN_{grn_item.grn.grn_number}",
                performed_by=request.user,
            )

            grn_item.received_quantity = max(Decimal('0.000'), grn_item.received_quantity - qty)
            if grn_item.putaway_quantity >= grn_item.received_quantity:
                grn_item.is_putaway_completed = True
            grn_item.save(update_fields=['received_quantity', 'is_putaway_completed'])

            grn = grn_item.grn
            all_done = not grn.items.filter(is_putaway_completed=False).exists()
            any_done = grn.items.filter(putaway_quantity__gt=Decimal('0.000')).exists()
            if all_done:
                grn.status = 'PUTAWAY_COMPLETED'
                bill_ref = str(grn.distributor_invoice_number or '').strip()
                if bill_ref.upper().startswith('BOX-'):
                    TransferBox.objects.filter(box_barcode=bill_ref[4:].strip(), status='RECEIVED_DOCK').update(status='PUTAWAY_COMPLETED')
            elif any_done:
                grn.status = 'PARTIALLY_PUTAWAY'
            grn.notes = f"{grn.notes or ''}\n[{reason}: {qty}x {grn_item.product.name} quarantined to {dmg_bin.barcode}]".strip()
            grn.save(update_fields=['status', 'notes'])

        return Response({
            'success': True,
            'message': f'{qty} unit(s) of {grn_item.product.name} marked as {reason} and moved to {dmg_bin.barcode}.',
            'damaged_bin': dmg_bin.barcode,
            'remaining_to_putaway': float(grn_item.remaining_to_putaway),
            'grn_status': grn.status,
        })


class ProductBatchesListView(APIView):
    """
    Returns all active batches of a product scoped to the authorized store for Multi-MRP display and adjustments.
    GET /api/inventory/procurement/product-batches/?product_id=<id>&store_id=<id>
    """
    permission_classes = [IsStaffOrAdmin]

    def get(self, request):
        product_id = request.query_params.get('product_id')
        store_id, err_resp = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err_resp:
            return err_resp

        if not product_id:
            return Response({'error': 'product_id parameter is required'}, status=status.HTTP_400_BAD_REQUEST)

        product = get_object_or_404(Product, id=product_id)

        inv_qs = Inventory.objects.filter(product=product, batch__isnull=False).select_related('batch', 'batch__vendor', 'bin')
        if store_id:
            inv_qs = inv_qs.filter(store_id=store_id)
        elif not is_global_admin(request.user):
            inv_qs = inv_qs.filter(store_id__in=get_user_allowed_store_ids(request.user))

        batches = []
        for inv in inv_qs:
            b = inv.batch
            batches.append({
                'inventory_id': inv.id,
                'batch_id': b.id,
                'batch_number': b.batch_number,
                'vendor_name': b.vendor.name if b.vendor_id else '',
                'mrp': float(b.mrp or 0.0),
                'selling_price': float(b.selling_price) if b.selling_price else None,
                'purchase_price': float(b.purchase_price or 0.0),
                'cost_pending': bool(b.cost_pending),
                'expiry_date': b.expiry_date,
                'manufacture_date': b.manufacture_date,
                'bin_barcode': inv.bin.barcode if inv.bin else 'Unassigned',
                'on_hand': float(inv.on_hand),
                'available': float(inv.available)
            })

        return Response({
            'success': True,
            'product': {
                'id': product.id,
                'name': product.name,
                'barcode': product.barcode or '',
                'default_mrp': float(product.mrp or 0.0)
            },
            'total_batches': len(batches),
            'batches': batches
        })
