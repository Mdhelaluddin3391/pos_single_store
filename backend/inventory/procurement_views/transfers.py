import logging
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.models import Product
from core.permissions import IsStaffOrAdmin
from core.utils.stores import is_global_admin, resolve_authorized_store_id, user_can_access_store
from inventory.models import (
    Inventory,
    InventoryBatch,
    StockMovement,
    GoodsReceiptNote,
    GRNItem,
    StoreTransferOrder,
    TransferBox,
    TransferBoxItem,
)
from inventory.services import get_or_create_damaged_bin
from vendors.models import Vendor
from warehouse.models import Store

logger = logging.getLogger(__name__)

from .purchase_orders import generate_grn_number, to_decimal


def generate_transfer_number():
    """Generates unique Transfer number: STO-YYYYMM-XXXX"""
    now = timezone.now()
    prefix = f"STO-{now.strftime('%Y%m')}"
    latest = StoreTransferOrder.objects.filter(transfer_number__startswith=prefix).order_by('-id').first()
    if latest:
        try:
            seq = int(latest.transfer_number.split('-')[-1]) + 1
        except Exception:
            seq = 1
    else:
        seq = 1
    return f"{prefix}-{seq:04d}"


class OutboundTransferView(APIView):
    """
    Mega Store / Dark Store Reverse Return:
    GET  /api/inventory/procurement/outbound-transfer/ -> List incoming pending boxes & outgoing dispatch status.
    POST /api/inventory/procurement/outbound-transfer/ -> Pack and Dispatch items into a Transfer Box / Tote.
    """
    permission_classes = [IsStaffOrAdmin]

    def get(self, request):
        store_id, err_resp = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err_resp:
            return err_resp

        base_qs = (
            TransferBox.objects.select_related('transfer', 'transfer__source_store', 'destination_store')
            .prefetch_related('items__product')
            .order_by('-id')
        )

        # Map box_barcode -> pending dock putaway units so Admin/Mega Store sees what's still awaiting shelf putaway
        grn_pending_map = {}
        for gi in (
            GRNItem.objects.filter(
                is_putaway_completed=False,
                grn__distributor_invoice_number__istartswith='BOX-'
            )
            .select_related('grn')
        ):
            code = str(gi.grn.distributor_invoice_number or '').strip()[4:].upper()
            grn_pending_map[code] = grn_pending_map.get(code, Decimal('0.000')) + (gi.remaining_to_putaway or Decimal('0.000'))

        def _serialize_box(b):
            line_items = [
                {
                    'product_id': bi.product_id,
                    'product_name': bi.product.name,
                    'product_barcode': bi.product.barcode or '',
                    'quantity': float(bi.quantity or 0),
                    'received_quantity': float(bi.received_quantity or 0),
                    'damaged_quantity': float(bi.damaged_quantity or 0),
                }
                for bi in b.items.all()
            ]
            return {
                'id': b.id,
                'box_barcode': b.box_barcode,
                'status': b.status,
                'transfer_number': b.transfer.transfer_number if b.transfer else None,
                'transfer_type': b.transfer.transfer_type if b.transfer else 'REPLENISHMENT',
                'return_reason': b.transfer.return_reason if b.transfer else None,
                'source_store_id': b.transfer.source_store_id if b.transfer else None,
                'source_store_name': b.transfer.source_store.name if (b.transfer and b.transfer.source_store) else 'Mega Store',
                'destination_store_id': b.destination_store_id,
                'destination_store_name': b.destination_store.name if b.destination_store else '',
                'vehicle_number': b.transfer.vehicle_number if b.transfer else '',
                'total_items': len(line_items),
                'total_units': sum(x['quantity'] for x in line_items),
                'pending_putaway_units': float(grn_pending_map.get(b.box_barcode.upper(), Decimal('0.000'))),
                'created_at': b.created_at,
                'sealed_at': b.sealed_at,
                'received_at': b.received_at,
                'items': line_items,
            }

        if store_id:
            inc_qs = base_qs.filter(destination_store_id=store_id, status__in=['OPEN_PACKING', 'SEALED', 'IN_TRANSIT'])[:30]
            out_qs = base_qs.filter(transfer__source_store_id=store_id)[:30]
        else:
            inc_qs = base_qs.filter(status__in=['OPEN_PACKING', 'SEALED', 'IN_TRANSIT'])[:30]
            out_qs = base_qs[:30]

        incoming = [_serialize_box(b) for b in inc_qs]
        outgoing = [_serialize_box(b) for b in out_qs]
        return Response({
            'success': True,
            'incoming_count': len(incoming),
            'incoming_boxes': incoming,
            'outgoing_boxes': outgoing,
        })

    @transaction.atomic
    def post(self, request):
        data = request.data
        src_store_id, err_resp = resolve_authorized_store_id(request, raw_store_id=data.get('source_store_id'))
        if err_resp:
            return err_resp

        dest_store_id = data.get('destination_store_id')
        box_barcode = str(data.get('box_barcode', '')).strip().upper()
        items_data = data.get('items', [])
        dispatch_now = bool(data.get('dispatch_now', True))
        transfer_type = data.get('transfer_type', 'REPLENISHMENT')
        return_reason = data.get('return_reason', '')

        if not box_barcode:
            return Response({'error': 'box_barcode is required'}, status=status.HTTP_400_BAD_REQUEST)
        if not items_data:
            return Response({'error': 'At least one item must be packed into the box'}, status=status.HTTP_400_BAD_REQUEST)

        source_store = get_object_or_404(Store, id=src_store_id)
        if not dest_store_id and source_store.parent_hub_id:
            dest_store_id = source_store.parent_hub_id
        if not dest_store_id:
            return Response({'error': 'destination_store_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        dest_store = get_object_or_404(Store, id=dest_store_id)

        if source_store.id == dest_store.id:
            return Response({'error': 'Source and Destination stores cannot be identical.'}, status=status.HTTP_400_BAD_REQUEST)

        if source_store.tenant_id != dest_store.tenant_id:
            return Response({'error': 'Cross-tenant stock transfers are strictly prohibited.'}, status=status.HTTP_403_FORBIDDEN)

        from core.utils.stores import tenant_has_mega_store
        has_hub = tenant_has_mega_store(source_store.tenant_id)
        if (
            has_hub
            and source_store.store_type != 'MEGA_STORE'
            and dest_store.store_type != 'MEGA_STORE'
            and not is_global_admin(request.user)
        ):
            return Response(
                {'error': 'When a Mega Hub is active, child stores must return slow-moving or defective stock to the Mega Hub first (Reverse Return).'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if source_store.store_type != 'MEGA_STORE' and dest_store.store_type == 'MEGA_STORE' and transfer_type == 'REPLENISHMENT':
            transfer_type = 'REVERSE_RETURN'

        # 1. Resolve or create StoreTransferOrder in PACKING
        transfer = StoreTransferOrder.objects.select_for_update().filter(
            source_store=source_store,
            destination_store=dest_store,
            transfer_type=transfer_type,
            status__in=['DRAFT', 'PACKING']
        ).first()

        if not transfer:
            transfer = StoreTransferOrder.objects.create(
                transfer_number=generate_transfer_number(),
                transfer_type=transfer_type,
                source_store=source_store,
                destination_store=dest_store,
                status='PACKING',
                return_reason=return_reason,
                vehicle_number=data.get('vehicle_number', ''),
                driver_name=data.get('driver_name', ''),
                driver_phone=data.get('driver_phone', ''),
                notes=data.get('notes', ''),
                created_by=request.user
            )

        # 2. Register or safely reuse completed Tote/Box without clobbering in-transit dispatches
        existing_box = TransferBox.objects.select_for_update().filter(box_barcode=box_barcode).first()
        if existing_box:
            if existing_box.status in ['OPEN_PACKING', 'SEALED', 'IN_TRANSIT']:
                transaction.set_rollback(True)
                return Response(
                    {'error': f'Box {box_barcode} is currently {existing_box.status} and cannot be overwritten until received & put away.'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            existing_box.items.all().delete()
            box = existing_box
            box.transfer = transfer
            box.destination_store = dest_store
            box.status = 'OPEN_PACKING'
            box.sealed_at = None
            box.received_at = None
            box.save(update_fields=['transfer', 'destination_store', 'status', 'sealed_at', 'received_at'])
        else:
            box = TransferBox.objects.create(
                box_barcode=box_barcode,
                transfer=transfer,
                destination_store=dest_store,
                status='OPEN_PACKING'
            )

        # 3. Validate stock availability (excluding DMG bins & expired batches) & deduct cleanly with row locks
        today_date = timezone.now().date()
        packed_count = 0
        for it in items_data:
            pid = it.get('product_id')
            qty = to_decimal(it.get('quantity', 0), default='0')
            bid = it.get('batch_id')
            if not pid or qty <= Decimal('0.000'):
                transaction.set_rollback(True)
                return Response({'error': 'All packed items require a valid product_id and positive quantity.'}, status=status.HTTP_400_BAD_REQUEST)
            product = get_object_or_404(Product, id=pid)
            batch = InventoryBatch.objects.filter(id=bid).first() if bid else None

            inv_qs = (
                Inventory.objects.filter(store=source_store, product=product)
                .filter(Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today_date))
                .exclude(bin__shelf__rack__zone__code__iexact='DMG')
            )
            if batch:
                inv_qs = inv_qs.filter(batch=batch)
            inv_list = list(
                inv_qs.select_for_update(of=('self',)).order_by(
                    F('batch__expiry_date').asc(nulls_last=True),
                    F('batch__created_at').asc(nulls_last=True),
                )
            )
            total_avail = sum((max(Decimal('0.000'), inv.available) for inv in inv_list), Decimal('0.000'))
            if total_avail < qty:
                transaction.set_rollback(True)
                return Response(
                    {'error': f'Insufficient sellable stock for {product.name} in {source_store.name} (Available: {total_avail}, Requested: {qty}).'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            rem = qty
            for inv in inv_list:
                if rem <= Decimal('0.000'):
                    break
                take = min(max(Decimal('0.000'), inv.available), rem)
                if take <= Decimal('0.000'):
                    continue
                inv.on_hand = inv.on_hand - take
                inv.save(update_fields=['on_hand'])
                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='PICKING',
                    quantity=-take,
                    reference_id=f"DISPATCH_{transfer.transfer_number}_{box.box_barcode}",
                    performed_by=request.user
                )
                used_batch = batch or inv.batch
                item_mrp = used_batch.mrp if (used_batch and used_batch.mrp > 0) else (product.mrp or Decimal('0.00'))
                item_cost = used_batch.purchase_price if (used_batch and used_batch.purchase_price > 0) else Decimal('0.00')
                TransferBoxItem.objects.create(
                    box=box,
                    product=product,
                    batch=used_batch,
                    quantity=take,
                    mrp=item_mrp,
                    purchase_price=item_cost
                )
                rem -= take
            packed_count += 1

        if packed_count == 0 or not box.items.exists():
            transaction.set_rollback(True)
            return Response({'error': 'At least one item must be packed into the box.'}, status=status.HTTP_400_BAD_REQUEST)

        if dispatch_now:
            box.status = 'IN_TRANSIT'
            box.sealed_at = timezone.now()
            box.save(update_fields=['status', 'sealed_at', 'transfer', 'destination_store'])
            transfer.status = 'IN_TRANSIT'
            transfer.dispatched_at = timezone.now()
            transfer.dispatched_by = request.user
            transfer.save(update_fields=['status', 'dispatched_at', 'dispatched_by'])
        else:
            box.status = 'SEALED'
            box.sealed_at = timezone.now()
            box.save(update_fields=['status', 'sealed_at', 'transfer', 'destination_store'])

        from core.utils.audit import record_audit_log
        record_audit_log(
            action='TRANSFER_REVERSE_RETURN' if transfer.transfer_type == 'REVERSE_RETURN' else 'TRANSFER_DISPATCH',
            summary=f'{transfer.transfer_type}: {box.box_barcode} ({source_store.name} -> {dest_store.name})',
            request=request,
            store=source_store,
            target_model='TransferBox',
            target_id=box.box_barcode,
            changes={
                'transfer_number': transfer.transfer_number,
                'transfer_type': transfer.transfer_type,
                'return_reason': return_reason or '',
                'destination_store': dest_store.name,
                'items_count': box.items.count(),
                'status': box.status,
            },
        )
        return Response({
            'success': True,
            'message': f'Box {box.box_barcode} packed for {dest_store.name}. Status: {box.status}',
            'transfer_number': transfer.transfer_number,
            'transfer_type': transfer.transfer_type,
            'box_barcode': box.box_barcode,
            'total_items': box.items.count(),
            'status': box.status
        }, status=status.HTTP_201_CREATED)


class FastBoxInwardReceiveView(APIView):
    """
    Dark Store / Mega Store Reverse Inward:
    GET  /api/inventory/procurement/receive-box/?box_barcode=BOX-... -> Returns Box manifest for item-by-item scan verification.
    POST /api/inventory/procurement/receive-box/ -> Confirms box receipt & stages verified items for Put-Away (quarantines damaged units).
    """
    permission_classes = [IsStaffOrAdmin]

    def get(self, request):
        box_barcode = str(request.query_params.get('box_barcode', '')).strip().upper()
        if not box_barcode:
            return Response({'error': 'box_barcode query parameter is required.'}, status=status.HTTP_400_BAD_REQUEST)

        box = TransferBox.objects.select_related(
            'transfer', 'transfer__source_store', 'destination_store'
        ).filter(box_barcode=box_barcode).first()
        if not box:
            return Response({'error': f'Box "{box_barcode}" not found in system.'}, status=status.HTTP_404_NOT_FOUND)

        store_id, err_resp = resolve_authorized_store_id(request, raw_store_id=request.query_params.get('store_id'))
        if err_resp:
            return err_resp
        dest_store = get_object_or_404(Store, id=store_id)
        if box.destination_store_id and box.destination_store_id != dest_store.id and not is_global_admin(request.user):
            return Response(
                {'error': f'Box {box_barcode} is destined for {box.destination_store.name}, not {dest_store.name}.'},
                status=status.HTTP_403_FORBIDDEN
            )

        manifest_items = []
        for bi in box.items.select_related('product', 'batch').all():
            img_url = None
            if bi.product.image_primary:
                try:
                    img_url = bi.product.image_primary.url
                except Exception:
                    pass
            manifest_items.append({
                'box_item_id': bi.id,
                'product_id': bi.product_id,
                'product_name': bi.product.name,
                'product_barcode': bi.product.barcode or '',
                'product_sku': getattr(bi.product, 'sku', '') or bi.product.barcode or '',
                'image': img_url,
                'batch_id': bi.batch_id,
                'batch_number': bi.batch.batch_number if bi.batch else f"TR-{box_barcode}",
                'expiry_date': bi.batch.expiry_date if bi.batch else None,
                'mrp': float(bi.mrp or 0.0),
                'purchase_price': float(bi.purchase_price or 0.0),
                'expected_quantity': float(bi.quantity),
                'received_quantity': float(bi.received_quantity or 0.0),
                'damaged_quantity': float(bi.damaged_quantity or 0.0),
            })

        return Response({
            'success': True,
            'box_barcode': box.box_barcode,
            'status': box.status,
            'already_received': box.status in ['RECEIVED_DOCK', 'PUTAWAY_COMPLETED'],
            'transfer_number': box.transfer.transfer_number if box.transfer else None,
            'transfer_type': box.transfer.transfer_type if box.transfer else 'REPLENISHMENT',
            'source_store_name': box.transfer.source_store.name if (box.transfer and box.transfer.source_store) else 'Mega Store',
            'destination_store_id': box.destination_store_id,
            'destination_store_name': box.destination_store.name if box.destination_store else dest_store.name,
            'vehicle_number': box.transfer.vehicle_number if box.transfer else '',
            'total_items': len(manifest_items),
            'items': manifest_items,
        })

    @transaction.atomic
    def post(self, request):
        box_barcode = str(request.data.get('box_barcode', '')).strip().upper()
        if not box_barcode:
            return Response({'error': 'box_barcode is required'}, status=status.HTTP_400_BAD_REQUEST)

        box = TransferBox.objects.select_for_update(of=('self',)).select_related(
            'transfer', 'transfer__source_store', 'destination_store'
        ).filter(box_barcode=box_barcode).first()

        if not box:
            return Response({'error': f'Box "{box_barcode}" not found in system.'}, status=status.HTTP_404_NOT_FOUND)

        raw_sid = request.data.get('store_id')
        if not raw_sid and box.destination_store_id and user_can_access_store(request.user, box.destination_store_id):
            dest_store = box.destination_store
        else:
            store_id, err_resp = resolve_authorized_store_id(request, raw_store_id=raw_sid)
            if err_resp:
                return err_resp
            dest_store = get_object_or_404(Store, id=store_id)

        if box.destination_store_id and box.destination_store_id != dest_store.id:
            return Response(
                {'error': f'Box {box_barcode} is destined for {box.destination_store.name}, not {dest_store.name}.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if box.status == 'OPEN_PACKING':
            return Response({'error': f'Box {box_barcode} is still OPEN_PACKING at source store and has not been sealed/dispatched.'}, status=status.HTTP_400_BAD_REQUEST)

        # Check if already received
        if box.status in ['RECEIVED_DOCK', 'PUTAWAY_COMPLETED']:
            return Response({
                'success': True,
                'already_received': True,
                'message': f'Box {box_barcode} was already received at dock.',
                'box_barcode': box_barcode,
                'items_count': box.items.count()
            })

        box_items = list(box.items.select_related('product', 'batch').all())
        if not box_items:
            return Response({'error': f'Box {box_barcode} contains no items.'}, status=status.HTTP_400_BAD_REQUEST)

        verified_payload = request.data.get('verified_items')
        verified_by_bi_id = {}
        verified_by_pid = {}
        if isinstance(verified_payload, list):
            for entry in verified_payload:
                if not isinstance(entry, dict):
                    continue
                try:
                    if entry.get('box_item_id') not in (None, ''):
                        verified_by_bi_id[int(entry['box_item_id'])] = entry
                except (TypeError, ValueError):
                    pass
                try:
                    if entry.get('product_id') not in (None, ''):
                        verified_by_pid[int(entry['product_id'])] = entry
                except (TypeError, ValueError):
                    pass

        # Update box status
        box.status = 'RECEIVED_DOCK'
        box.received_at = timezone.now()
        box.save(update_fields=['status', 'received_at'])

        if box.transfer:
            t = box.transfer
            all_boxes_rcvd = not t.boxes.exclude(status__in=['RECEIVED_DOCK', 'PUTAWAY_COMPLETED']).exists()
            t.status = 'COMPLETED' if all_boxes_rcvd else 'PARTIALLY_RECEIVED'
            t.received_by = request.user
            t.received_at = timezone.now()
            t.save(update_fields=['status', 'received_by', 'received_at'])

        # Auto-create dock GRN using a deterministic unique synthetic phone per source store
        grn_num = generate_grn_number()
        src_store = box.transfer.source_store if box.transfer else None
        src_id = src_store.id if src_store else 0
        vendor_name = f"Transfer: {src_store.name if src_store else 'Mega Store'}"
        vendor_phone = f"99900{src_id:05d}"[:15]
        hub_vendor = Vendor.objects.filter(Q(phone=vendor_phone) | Q(name=vendor_name)).first()
        if not hub_vendor:
            hub_vendor = Vendor.objects.create(
                name=vendor_name,
                phone=vendor_phone,
                vendor_type='WHOLESALER_STOCKIST',
                credit_period_days=0,
            )

        grn = GoodsReceiptNote.objects.create(
            grn_number=grn_num,
            store=dest_store,
            vendor=hub_vendor,
            distributor_invoice_number=f"BOX-{box_barcode}",
            distributor_bill_amount=Decimal('0.00'),
            credit_period_days=0,
            status='STAGED_PENDING_PUTAWAY',
            received_by=request.user,
            notes=f"Auto-generated from Box Inward {box_barcode} (Transfer {box.transfer.transfer_number if box.transfer else 'Direct'})"
        )

        items_summary = []
        discrepancies = []
        total_damaged = Decimal('0.000')
        staged_count = 0

        for bi in box_items:
            v_entry = verified_by_bi_id.get(bi.id)
            if v_entry is None:
                v_entry = verified_by_pid.pop(bi.product_id, None)
            if v_entry is not None:
                good_qty = max(Decimal('0.000'), to_decimal(v_entry.get('verified_quantity', bi.quantity), default='0'))
                dmg_qty = max(Decimal('0.000'), to_decimal(v_entry.get('damaged_quantity', 0), default='0'))
            else:
                good_qty = bi.quantity
                dmg_qty = Decimal('0.000')

            bi.received_quantity = good_qty
            bi.damaged_quantity = dmg_qty
            bi.save(update_fields=['received_quantity', 'damaged_quantity'])

            short_qty = bi.quantity - (good_qty + dmg_qty)
            if short_qty != Decimal('0.000') or dmg_qty > Decimal('0.000'):
                discrepancies.append(f"{bi.product.name}: exp={bi.quantity}, good={good_qty}, dmg={dmg_qty}, short={short_qty}")

            if dmg_qty > Decimal('0.000'):
                total_damaged += dmg_qty
                dmg_bin = get_or_create_damaged_bin(dest_store)
                dmg_inv = Inventory.objects.select_for_update().filter(
                    store=dest_store,
                    product=bi.product,
                    batch=bi.batch,
                    bin=dmg_bin,
                ).first()
                if not dmg_inv:
                    dmg_inv = Inventory.objects.create(
                        store=dest_store,
                        product=bi.product,
                        batch=bi.batch,
                        bin=dmg_bin,
                        vendor=hub_vendor,
                        on_hand=Decimal('0.000'),
                        reserved=Decimal('0.000'),
                        quarantined=Decimal('0.000'),
                    )
                dmg_inv.on_hand = (dmg_inv.on_hand or Decimal('0.000')) + dmg_qty
                dmg_inv.quarantined = (dmg_inv.quarantined or Decimal('0.000')) + dmg_qty
                dmg_inv.save(update_fields=['on_hand', 'quarantined'])
                StockMovement.objects.create(
                    inventory=dmg_inv,
                    movement_type='DAMAGE',
                    quantity=dmg_qty,
                    reference_id=f"BOX_INWARD_DMG_{box_barcode}_{grn_num}",
                    performed_by=request.user,
                )

            if good_qty > Decimal('0.000'):
                staged_count += 1
                GRNItem.objects.create(
                    grn=grn,
                    product=bi.product,
                    batch_number=bi.batch.batch_number if bi.batch else f"TR-{box_barcode}",
                    mrp=bi.mrp,
                    purchase_price=bi.purchase_price,
                    manufacture_date=bi.batch.manufacture_date if bi.batch else None,
                    expiry_date=bi.batch.expiry_date if bi.batch else None,
                    received_quantity=good_qty,
                    putaway_quantity=Decimal('0.000'),
                    is_putaway_completed=False,
                    batch=bi.batch
                )

            items_summary.append({
                'product_name': bi.product.name,
                'expected_quantity': float(bi.quantity),
                'quantity': float(good_qty),
                'damaged_quantity': float(dmg_qty),
                'mrp': float(bi.mrp)
            })

        if discrepancies:
            grn.notes = f"{grn.notes}\nDiscrepancies: {'; '.join(discrepancies)}"
        if staged_count == 0:
            grn.status = 'PUTAWAY_COMPLETED'
            box.status = 'PUTAWAY_COMPLETED'
            box.save(update_fields=['status'])
            grn.save(update_fields=['status', 'notes'])
        elif discrepancies:
            grn.save(update_fields=['notes'])

        from core.utils.audit import record_audit_log
        record_audit_log(
            action='TRANSFER_RECEIVE',
            summary=f'Received box {box_barcode} at {dest_store.name} ({staged_count} SKUs, {float(total_damaged)} damaged)',
            request=request,
            store=dest_store,
            target_model='TransferBox',
            target_id=box_barcode,
            changes={
                'grn_number': grn.grn_number,
                'damaged_units': float(total_damaged),
                'discrepancies': discrepancies,
            },
        )
        return Response({
            'success': True,
            'message': f'Box {box_barcode} received at {dest_store.name} dock! {staged_count} SKU(s) staged for shelf putaway.',
            'box_barcode': box_barcode,
            'grn_number': grn.grn_number,
            'total_items': staged_count,
            'damaged_units': float(total_damaged),
            'discrepancies': discrepancies,
            'items': items_summary
        })
