import logging
from decimal import Decimal
from django.db.models import Q
from django.utils import timezone
from ..models import Inventory, InventoryBatch, StockMovement

logger = logging.getLogger(__name__)

from .units import get_product_weight_ratio
from .expiry import calculate_expiry_from_mfg, get_or_create_damaged_bin


def process_inbound_receiving(user, data, store=None):
    """
    Unified Inbound Receiving business logic shared between Admin Web and Store Mobile App.
    Guarantees consistent batch creation, expiry calculation, putaway bin resolution,
    stock movement audit logs, and variant pricing synchronization.
    Returns: (result_dict, error_message, status_code)
    """
    from decimal import Decimal, InvalidOperation
    from django.utils import timezone
    from django.db import transaction
    from ..models import Inventory, InventoryBatch, StockMovement, InboundLog
    from catalog.models import Product, StoreProduct
    from warehouse.models import Bin, Store
    from core.utils.dates import parse_indian_date

    if store is None:
        from core.utils.stores import is_global_admin, user_can_access_store
        store_id = data.get('store_id') or data.get('store')
        if store_id:
            try:
                parsed_sid = int(store_id)
            except (TypeError, ValueError):
                return None, 'Invalid store_id.', 400
            if getattr(user, 'is_authenticated', False) and not user_can_access_store(user, parsed_sid):
                return None, 'You do not have permission for this store.', 403
            store = Store.objects.filter(id=parsed_sid).first()
        if not store:
            store = getattr(user, 'store', None)
        if not store and user and hasattr(user, 'registered_stores') and user.registered_stores.exists():
            store = user.registered_stores.first()
        if not store and (not getattr(user, 'is_authenticated', False) or is_global_admin(user)):
            store = Store.objects.filter(is_active=True).first() or Store.objects.first()

    if not store:
        return None, 'No active store found in the system. Please configure a store.', 400

    product_id = data.get('product_id')
    try:
        quantity = Decimal(str(data.get('total_quantity') or 0))
        damaged_qty = Decimal(str(data.get('damaged_quantity') or 0))
        unit_price_raw = data.get('unit_price') or data.get('purchase_price')
        if data.get('total_price') not in (None, ''):
            total_price = Decimal(str(data.get('total_price') or 0.0))
        elif unit_price_raw not in (None, ''):
            total_price = (Decimal(str(unit_price_raw)) * quantity).quantize(Decimal('0.01'))
        else:
            total_price = Decimal('0.00')
        mrp = Decimal(str(data.get('mrp') or 0.0))
    except (InvalidOperation, TypeError, ValueError):
        return None, 'Invalid numeric fields.', 400
    cost_pending_flag = str(data.get('cost_pending', '')).lower() in ('true', '1', 'yes') or bool(data.get('cost_pending') is True)

    if quantity < 0 or damaged_qty < 0 or total_price < 0 or mrp < 0:
        return None, 'Quantities and monetary amounts cannot be negative.', 400

    if not product_id or (quantity <= 0 and damaged_qty <= 0):
        return None, 'product_id and positive quantity or damaged_quantity are required.', 400

    if damaged_qty > quantity and quantity > 0:
        damaged_qty = quantity
    good_qty = max(Decimal('0.000'), quantity - damaged_qty)

    try:
        product = Product.objects.get(id=product_id)
    except Product.DoesNotExist:
        return None, 'Product not found.', 404

    # Auto-route loose commodity child variant -> master bulk commodity with weight scaling
    if getattr(product, 'parent_product_id', None) and (getattr(product.parent_product, 'is_loose_item', False) or getattr(product, 'is_loose_item', False)):
        ratio, parent_prod = get_product_weight_ratio(product)
        if parent_prod:
            product = parent_prod
            if ratio > Decimal('0.000') and ratio != Decimal('1.000'):
                quantity = (quantity * ratio).quantize(Decimal('0.001'))
                damaged_qty = (damaged_qty * ratio).quantize(Decimal('0.001'))
                good_qty = max(Decimal('0.000'), quantity - damaged_qty)
                if mrp > Decimal('0.00'):
                    mrp = (mrp / ratio).quantize(Decimal('0.01'))
                if quantity <= Decimal('0.000'):
                    return None, 'Scaled quantity must be greater than 0.', 400

    # Parse and validate manufacture date if provided (accepts DD-MM-YYYY, DD/MM/YYYY, or YYYY-MM-DD)
    manufacture_date = data.get('manufacture_date')
    shelf_life_value = data.get('shelf_life_value')
    shelf_life_unit = data.get('shelf_life_unit')
    if manufacture_date and str(manufacture_date).strip():
        mfg_date_obj = parse_indian_date(manufacture_date)
        if not mfg_date_obj:
            return None, 'Invalid manufacture date format. Please use DD-MM-YYYY or YYYY-MM-DD.', 400
        manufacture_date = str(mfg_date_obj)
    else:
        manufacture_date = None

    # Auto-calculate expiry_date from MFD + shelf life if expiry_date not provided directly
    expiry_date = data.get('expiry_date')
    if (not expiry_date or not str(expiry_date).strip()) and manufacture_date:
        shelf_val = shelf_life_value or product.shelf_life_value
        shelf_unit = shelf_life_unit or product.shelf_life_unit or 'months'
        if shelf_val:
            calc_exp = calculate_expiry_from_mfg(manufacture_date, shelf_val, shelf_unit)
            if calc_exp:
                expiry_date = str(calc_exp)

    if product.is_food and not expiry_date:
        return None, 'Expiry date (or valid Manufacture Date with shelf life) is mandatory for food items.', 400

    if expiry_date and str(expiry_date).strip():
        exp_date_obj = parse_indian_date(expiry_date)
        if not exp_date_obj:
            return None, 'Invalid expiry date format. Please use DD-MM-YYYY or YYYY-MM-DD.', 400
        if exp_date_obj < timezone.now().date():
            return None, 'Expiry date cannot be in the past.', 400
        expiry_date = str(exp_date_obj)
    else:
        expiry_date = None

    bin_barcode = data.get('bin_location')
    if not bin_barcode or not str(bin_barcode).strip():
        if not getattr(store, 'bin_tracking_enabled', True):
            from inventory.services import get_or_create_default_floor_bin
            bin_obj = get_or_create_default_floor_bin(store)
            bin_barcode = bin_obj.barcode
        else:
            return None, 'Bin Location is strictly required for Inbound Putaway. Please select or scan a warehouse bin.', 400
    else:
        bin_obj = Bin.resolve_from_barcode(store, bin_barcode)
        if not bin_obj:
            return None, f'Bin location "{bin_barcode}" does not exist in store "{store.name}". Please select or scan a valid warehouse bin.', 400

    with transaction.atomic():
        per_piece_price = (total_price / quantity).quantize(Decimal('0.01')) if (quantity > 0 and total_price > 0) else Decimal('0.00')

        # Resolve optional Vendor (Direct Wholesale / Self Purchase resolves to WHOLESALER_STOCKIST if present)
        vendor_id = data.get('vendor_id') or data.get('vendor')
        vendor_obj = None
        from vendors.models import Vendor
        if vendor_id and str(vendor_id).strip() and str(vendor_id).strip().lower() not in ['null', 'none', '', '0', 'self']:
            try:
                vendor_obj = Vendor.objects.filter(id=int(vendor_id), is_active=True).first()
            except Exception:
                vendor_obj = None
        else:
            vendor_obj = Vendor.objects.filter(
                Q(name__iexact='Self') | Q(vendor_type='WHOLESALER_STOCKIST') | Q(name__icontains='Direct Wholesale') | Q(name__icontains='Self'),
                is_active=True
            ).first()

        is_consignment_vendor = bool(vendor_obj and getattr(vendor_obj, 'vendor_type', '') == 'CONSIGNMENT_PARTNER')
        if is_consignment_vendor:
            # Consignment partners settle via commission on sale; upfront purchase cost is 0 and not pending
            total_price = Decimal('0.00')
            per_piece_price = Decimal('0.00')
            is_cost_pending = False
        else:
            is_cost_pending = bool(cost_pending_flag or (per_piece_price <= Decimal('0.00')))

        # 1. Log Inbound for sound units placed on active shelf
        inbound_log = None
        if good_qty > Decimal('0.000'):
            inbound_log = InboundLog.objects.create(
                store=store,
                product=product,
                vendor=vendor_obj,
                quantity=good_qty,
                total_price=total_price,
                per_piece_price=per_piece_price,
                mrp=mrp,
                manufacture_date=manufacture_date,
                expiry_date=expiry_date,
                bin_location=bin_obj,
                performed_by=user if getattr(user, 'is_authenticated', False) else None
            )

        # 2. Update product MRP if newer
        current_prod_mrp = Decimal(str(product.mrp or '0.00'))
        if mrp > Decimal('0.00') and mrp != current_prod_mrp:
            product.mrp = mrp
            product.save(update_fields=['mrp'])
            if getattr(product, 'is_loose_item', False) or product.variants.exists():
                from catalog.pricing_services import propagate_parent_mrp_to_variants
                propagate_parent_mrp_to_variants(product)

        # 3. Create or update batch (guard global batch_number uniqueness against cross-product collision)
        import uuid
        batch_number = str(data.get('batch_number') or '').strip()
        if not batch_number:
            batch_number = f"{(product.sku or product.barcode or 'SKU')[:40]}-INB-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"

        batch = InventoryBatch.objects.filter(batch_number=batch_number).first()
        if batch and batch.product_id != product.id:
            batch_number = f"{batch_number[:75]}-P{product.id}-{uuid.uuid4().hex[:4].upper()}"
            batch = None
        batch_mrp = mrp if mrp > Decimal('0.00') else current_prod_mrp
        if batch:
            if per_piece_price > 0:
                batch.purchase_price = per_piece_price
                batch.cost_pending = False
            elif is_cost_pending:
                batch.cost_pending = True
            if batch_mrp > 0:
                batch.mrp = batch_mrp
            if manufacture_date:
                batch.manufacture_date = manufacture_date
            if expiry_date:
                batch.expiry_date = expiry_date
            if vendor_obj and not batch.vendor:
                batch.vendor = vendor_obj
            batch.save()
        else:
            batch = InventoryBatch.objects.create(
                product=product,
                vendor=vendor_obj,
                batch_number=batch_number[:100],
                purchase_price=per_piece_price,
                cost_pending=is_cost_pending,
                mrp=batch_mrp,
                manufacture_date=manufacture_date,
                expiry_date=expiry_date
            )

        # 4. Create or update Inventory (sound/good units -> shelf bin, damaged units -> DMG bin)
        inv = None
        if good_qty > Decimal('0.000'):
            inv = Inventory.objects.select_for_update().filter(
                store=store,
                product=product,
                bin=bin_obj,
                batch=batch
            ).first()
            if not inv:
                inv = Inventory.objects.create(
                    store=store,
                    product=product,
                    vendor=vendor_obj,
                    bin=bin_obj,
                    batch=batch,
                    on_hand=0,
                    reserved=0,
                    quarantined=0
                )
            else:
                if vendor_obj and not inv.vendor:
                    inv.vendor = vendor_obj
            inv.on_hand += good_qty
            inv.save()

        dmg_bin_obj = None
        if damaged_qty > Decimal('0.000'):
            dmg_bin_obj = get_or_create_damaged_bin(store)
            dmg_inv = Inventory.objects.select_for_update().filter(
                store=store,
                product=product,
                bin=dmg_bin_obj,
                batch=batch
            ).first()
            if not dmg_inv:
                dmg_inv = Inventory.objects.create(
                    store=store,
                    product=product,
                    vendor=vendor_obj,
                    bin=dmg_bin_obj,
                    batch=batch,
                    on_hand=0,
                    reserved=0,
                    quarantined=0
                )
            dmg_inv.on_hand += damaged_qty
            dmg_inv.quarantined += damaged_qty
            dmg_inv.save(update_fields=['on_hand', 'quarantined'])

            StockMovement.objects.create(
                inventory=dmg_inv,
                movement_type='DAMAGE',
                quantity=damaged_qty,
                reference_id=f'INBOUND_DAMAGED_{batch.batch_number}_BIN_{dmg_bin_obj.barcode}',
                performed_by=user if getattr(user, 'is_authenticated', False) else None
            )

        # 5. Create or update StoreProduct only if sound units entered active stock
        store_prod = None
        if good_qty > Decimal('0.000'):
            store_prod, created = StoreProduct.objects.get_or_create(
                store=store,
                product=product,
                defaults={
                    'is_active': bool(product.sku_status in ('LIVE', 'POS_ONLY') and product.is_active),
                    'price': mrp if mrp > Decimal('0.00') else product.mrp,
                }
            )
            sp_update_fields = []
            today_date = timezone.now().date()
            if expiry_date:
                existing_exp = store_prod.expiry_date
                if isinstance(existing_exp, str):
                    existing_exp = parse_indian_date(existing_exp)
                if not existing_exp or existing_exp < today_date or exp_date_obj < existing_exp:
                    store_prod.expiry_date = expiry_date
                    sp_update_fields.append('expiry_date')
            new_mrp = mrp if mrp > Decimal('0.00') else Decimal(str(product.mrp or '0.00'))
            if not created and new_mrp > Decimal('0.00') and Decimal(str(store_prod.price or '0.00')) > new_mrp:
                store_prod.price = new_mrp
                sp_update_fields.append('price')
            if sp_update_fields:
                store_prod.save(update_fields=sp_update_fields)

            # 6. Auto-activate child pack size variants in this store and sync proportional pricing
            if product.variants.exists():
                from catalog.pricing_services import propagate_parent_store_price_to_variants
                propagate_parent_store_price_to_variants(store_prod)
                if expiry_date:
                    for v in product.variants.all():
                        v_sp = StoreProduct.objects.filter(store=store, product=v).first()
                        if v_sp and not v_sp.expiry_date:
                            v_sp.expiry_date = expiry_date
                            v_sp.save(update_fields=['expiry_date'])

        # 7. Log stock movement + unified completed GRN record for Direct Putaway audit trail
        if inv is not None and good_qty > Decimal('0.000'):
            StockMovement.objects.create(
                inventory=inv,
                movement_type='INBOUND',
                quantity=good_qty,
                reference_id=f'INBOUND_{batch.batch_number}_BIN_{bin_obj.barcode}',
                performed_by=user if getattr(user, 'is_authenticated', False) else None
            )
            try:
                from ..models import GoodsReceiptNote, GRNItem
                from ..procurement_views.purchase_orders import generate_grn_number
                if vendor_obj:
                    grn_num = generate_grn_number()
                    challan_num = str(data.get('distributor_invoice_number') or '').strip() or f"DIR-{timezone.now().strftime('%y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
                    grn = GoodsReceiptNote.objects.create(
                        grn_number=grn_num,
                        store=store,
                        vendor=vendor_obj,
                        distributor_invoice_number=challan_num,
                        distributor_bill_amount=total_price,
                        credit_period_days=0 if is_consignment_vendor else int(getattr(vendor_obj, 'credit_period_days', 0) or 0),
                        due_date=timezone.now().date(),
                        status='PUTAWAY_COMPLETED',
                        received_by=user if getattr(user, 'is_authenticated', False) else None,
                        notes='Direct Inbound & Putaway',
                    )
                    GRNItem.objects.create(
                        grn=grn,
                        product=product,
                        batch_number=batch.batch_number,
                        mrp=batch_mrp,
                        purchase_price=per_piece_price,
                        cost_pending=is_cost_pending,
                        manufacture_date=manufacture_date,
                        expiry_date=expiry_date,
                        received_quantity=good_qty,
                        putaway_quantity=good_qty,
                        target_bin=bin_obj,
                        is_putaway_completed=True,
                        batch=batch,
                        putaway_at=timezone.now(),
                        putaway_by=user if getattr(user, 'is_authenticated', False) else None,
                    )
            except Exception as grn_err:
                logger.warning(f"Non-fatal GRN audit record skipped on direct putaway: {grn_err}")

        # 7b. Log DistributorInvoice / Spot Cash Memo so direct putaway stays in vendor accounts ledger
        if vendor_obj and total_price > Decimal('0.00') and getattr(vendor_obj, 'vendor_type', '') != 'CONSIGNMENT_PARTNER':
            from datetime import timedelta
            from vendors.models import DistributorInvoice
            is_self = getattr(vendor_obj, 'vendor_type', '') in ['WHOLESALER_STOCKIST', 'LOCAL_PRODUCE']
            try:
                credit_days = 0 if is_self else max(0, int(
                    data.get('credit_period_days')
                    if data.get('credit_period_days') not in [None, '']
                    else (getattr(vendor_obj, 'credit_period_days', 15) or 15)
                ))
            except (TypeError, ValueError):
                credit_days = 0 if is_self else 15
            inv_num = str(data.get('distributor_invoice_number') or '').strip()
            today = timezone.now().date()
            if inv_num:
                existing_bill = DistributorInvoice.objects.filter(
                    vendor=vendor_obj,
                    store=store,
                    invoice_number=inv_num,
                    invoice_date=today,
                ).first()
            else:
                existing_bill = None
                prefix = 'CASH-MEMO' if is_self and credit_days == 0 else 'DIR-INB'
                inv_num = f"{prefix}-{timezone.now().strftime('%y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"

            if existing_bill:
                existing_bill.total_amount = (existing_bill.total_amount or Decimal('0.00')) + total_price
                if existing_bill.status == 'PAID':
                    existing_bill.paid_amount = existing_bill.total_amount
                existing_bill.save(update_fields=['total_amount', 'paid_amount'])
            else:
                is_paid_cash = bool(is_self and credit_days == 0)
                DistributorInvoice.objects.create(
                    vendor=vendor_obj,
                    store=store,
                    invoice_number=inv_num,
                    invoice_date=today,
                    credit_period_days=credit_days,
                    due_date=today + timedelta(days=credit_days),
                    total_amount=total_price,
                    paid_amount=total_price if is_paid_cash else Decimal('0.00'),
                    status='PAID' if is_paid_cash else 'UNPAID',
                    payment_method='CASH' if is_paid_cash else None,
                    paid_at=timezone.now() if is_paid_cash else None,
                    paid_by=user if (is_paid_cash and getattr(user, 'is_authenticated', False)) else None,
                    notes=f'Auto-logged from Direct Putaway {batch.batch_number}',
                )

        # 8. Dispatch Vendor Inbound SMS (Clean English transactional notification)
        if vendor_obj and getattr(vendor_obj, 'phone', None) and good_qty > Decimal('0.000'):
            try:
                from core.tasks import send_vendor_inbound_alert_task
                effective_sp = store_prod.price if store_prod and store_prod.price else (mrp or product.mrp or Decimal('0.00'))
                transaction.on_commit(lambda: send_vendor_inbound_alert_task.delay(
                    vendor_id=vendor_obj.id,
                    product_name=product.name,
                    quantity=float(good_qty),
                    purchase_price=float(per_piece_price),
                    selling_price=float(effective_sp),
                    batch_number=batch.batch_number,
                    store_name=store.name
                ))
            except Exception as notify_err:
                logger.warning(f"Failed to queue vendor inbound alert: {notify_err}")

        return {
            'message': f'Inbound logged successfully for {product.name}',
            'inbound_id': inbound_log.id if inbound_log else None,
            'batch_number': batch.batch_number,
            'per_piece_price': per_piece_price,
            'product_id': product.id,
            'store_id': store.id,
            'current_stock': inv.on_hand if inv else Decimal('0.000'),
            'damaged_units': damaged_qty,
            'damaged_bin': dmg_bin_obj.barcode if dmg_bin_obj else None,
            'bin': bin_obj.barcode
        }, None, 200
