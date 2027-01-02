import uuid
from decimal import Decimal, InvalidOperation
from rest_framework import viewsets, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response
from rest_framework.decorators import action
from core.permissions import IsEmployee, IsManagerOrAdmin, IsInventoryOrAdmin, IsPickerOrWarehouse
from django.db.models import Q, Sum
from django.utils import timezone
from .models import InventoryBatch, Inventory, StockMovement, CycleCount, CycleCountItem
from .serializers import (
    InventoryBatchSerializer, InventorySerializer, StockMovementSerializer,
    CycleCountSerializer, CycleCountItemSerializer
)
from core.utils.stores import (
    resolve_authorized_store_id,
    user_can_access_store,
    get_user_allowed_store_ids,
)


class InventoryBatchViewSet(viewsets.ModelViewSet):
    queryset = InventoryBatch.objects.all()
    serializer_class = InventoryBatchSerializer

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsPickerOrWarehouse()]
        return [IsInventoryOrAdmin()]

    def get_queryset(self):
        qs = super().get_queryset().select_related('product').annotate(total_qty=Sum('inventory__on_hand')).order_by('-id')
        allowed = get_user_allowed_store_ids(self.request.user)
        if allowed is not None:
            if not allowed:
                return InventoryBatch.objects.none()
            qs = qs.filter(
                Q(inventory__store_id__in=allowed) | Q(grnitem__grn__store_id__in=allowed)
            ).distinct()
        return qs


class InventoryViewSet(viewsets.ModelViewSet):
    queryset = Inventory.objects.select_related('product', 'bin', 'batch', 'store', 'vendor').all()
    serializer_class = InventorySerializer

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [IsInventoryOrAdmin()]
        return [IsPickerOrWarehouse()]

    def get_queryset(self):
        qs = super().get_queryset()
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(store_id=sid)
        product_id = self.request.query_params.get('product_id')
        if product_id and str(product_id).isdigit():
            qs = qs.filter(product_id=int(product_id))
        return qs

    @action(detail=False, methods=['post'])
    def sweep_expired(self, request):
        from .services import sweep_expired_inventory
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        count = sweep_expired_inventory(
            store_id=store_id,
            performed_by=request.user,
            reference_prefix='AUTO_EXPIRED_SWEEP',
        )
        return Response({'message': f'Removed {count} expired items from active shelf inventory (reserved stock was preserved).'})

    @action(detail=False, methods=['post'])
    def onboard(self, request):
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        from warehouse.models import Store, Bin
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({'error': 'No active store found in the system.'}, status=status.HTTP_400_BAD_REQUEST)
            
        try:
            pid = int(request.data.get('product_id'))
        except (TypeError, ValueError):
            return Response({'error': 'Valid product_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            quantity = Decimal(str(request.data.get('quantity', 1)))
        except (TypeError, ValueError, InvalidOperation):
            return Response({'error': 'quantity must be a valid number.'}, status=status.HTTP_400_BAD_REQUEST)
            
        try:
            purchase_price = Decimal(str(request.data.get('purchase_price', '0.00'))).quantize(Decimal('0.01'))
            if not purchase_price.is_finite() or purchase_price < Decimal('0.00'):
                return Response({'error': 'purchase_price must be a valid non-negative number.'}, status=status.HTTP_400_BAD_REQUEST)
        except (TypeError, ValueError, InvalidOperation):
            return Response({'error': 'purchase_price must be a valid number.'}, status=status.HTTP_400_BAD_REQUEST)
            
        bin_barcode = request.data.get('bin_barcode')
        if bin_barcode:
            bin_barcode = str(bin_barcode).strip().upper()
        use_default_floor_bin = False
        if not bin_barcode and not getattr(store, 'bin_tracking_enabled', True):
            use_default_floor_bin = True

        if not pid or quantity <= 0 or (not bin_barcode and not use_default_floor_bin):
            return Response({'error': 'product_id, quantity, and bin_barcode are required.'}, status=status.HTTP_400_BAD_REQUEST)
            
        from catalog.models import Product
        from django.db import transaction
        
        try:
            product = Product.objects.get(id=pid)
        except Product.DoesNotExist:
            return Response({'error': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)
            
        # Auto-route to master bulk item ONLY if this is a loose commodity variant
        if getattr(product, 'parent_product_id', None) and (getattr(product.parent_product, 'is_loose_item', False) or getattr(product, 'is_loose_item', False)):
            product = product.parent_product
            
        with transaction.atomic():
            if use_default_floor_bin:
                from inventory.services import get_or_create_default_floor_bin
                bin_obj = get_or_create_default_floor_bin(store)
                bin_barcode = bin_obj.barcode
            else:
                bin_obj = Bin.resolve_from_barcode(store, bin_barcode)
                if not bin_obj:
                    return Response({'error': f'Bin {bin_barcode} does not exist in store {store.name}.'}, status=status.HTTP_400_BAD_REQUEST)
            if getattr(bin_obj.shelf.rack.zone, 'code', '').upper() == 'DMG':
                return Response({'error': f'Cannot onboard sound stock into Damaged Bin {bin_obj.barcode}.'}, status=status.HTTP_400_BAD_REQUEST)
                
            today = timezone.now().date()
            store_bids = Inventory.objects.filter(
                store=store, product=product, batch__isnull=False
            ).values_list('batch_id', flat=True)
            batch = (
                InventoryBatch.objects.filter(
                    product=product,
                    created_at__date=today,
                    purchase_price=purchase_price,
                    id__in=store_bids,
                ).first()
                or InventoryBatch.objects.filter(product=product, created_at__date=today, purchase_price=purchase_price).first()
            )
            if not batch:
                batch = InventoryBatch.objects.create(
                    product=product,
                    # Use SKU as primary identifier (SKU defaults to barcode if not set)
                    batch_number=f"{product.sku or product.barcode}-{timezone.now().strftime('%Y%m%d%H%M%S%f')[:18]}",
                    purchase_price=purchase_price
                )
            
            inventory = Inventory.objects.select_for_update().filter(store=store, product=product, bin=bin_obj, batch=batch).first()
            
            if not inventory:
                inventory = Inventory.objects.create(
                    store=store,
                    product=product,
                    batch=batch,
                    bin=bin_obj,
                    on_hand=0
                )
                
            from catalog.models import StoreProduct
            # Only auto-activate in storefront when the SKU itself is LIVE and active
            StoreProduct.objects.get_or_create(
                store=store,
                product=product,
                defaults={
                    'is_active': bool(product.sku_status in ('LIVE', 'POS_ONLY') and product.is_active),
                    'price': product.mrp,
                }
            )
                
            inventory.on_hand += quantity
            inventory.save()
            
            StockMovement.objects.create(
                inventory=inventory,
                movement_type='INBOUND',
                quantity=quantity,
                reference_id=f'STORE_ONBOARD_BIN_{bin_obj.barcode}',
                performed_by=request.user
            )
            
        return Response({'message': f'Successfully onboarded {quantity} x {product.name} to {bin_barcode}.'})

    @action(detail=False, methods=['post'], url_path='quick_pos_onboard')
    def quick_pos_onboard(self, request):
        """
        Ultra-fast POS-Only Product Creation & Stock Entry (Store App & POS Terminal).
        Accepts minimal fields: name, barcode (optional -> auto-generated), purchase_price,
        selling_price, quantity, optional mrp, expiry_date, gst_rate, unit, category_id, search_keywords.
        Creates Product with sku_status='POS_ONLY' (hidden from Online Customer App) +
        StoreProduct + InventoryBatch + Inventory + StockMovement in one atomic transaction.
        """
        from django.db import transaction
        from catalog.models import Category, Product, StoreProduct
        from catalog.barcode_services import normalize_barcode, find_product_by_barcode, build_pos_product_payload
        from inventory.models import InboundLog
        from warehouse.models import Store, Zone, Rack, Shelf, Bin
        from core.utils.dates import parse_indian_date

        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=sid, is_active=True).first()
        if not store:
            return Response({'error': 'No active store found.'}, status=status.HTTP_400_BAD_REQUEST)

        raw_barcode = str(request.data.get('barcode') or '').strip()
        clean_barcode = normalize_barcode(raw_barcode) if raw_barcode else ''
        allow_existing = str(request.data.get('allow_existing', '')).lower() in ('true', '1', 'yes') or bool(request.data.get('allow_existing') is True)
        existing_product = find_product_by_barcode(clean_barcode) if clean_barcode else None

        if existing_product and not allow_existing:
            return Response(
                {
                    'error': f'Barcode "{existing_product.barcode}" already exists ({existing_product.name}).',
                    'existing_product_id': existing_product.id,
                    'existing_product_name': existing_product.name,
                },
                status=status.HTTP_409_CONFLICT,
            )

        name = str(request.data.get('name') or '').strip()
        if not existing_product and not name:
            return Response({'error': 'Product name is required.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            selling_price = Decimal(str(request.data.get('selling_price') or 0))
            purchase_price = Decimal(str(request.data.get('purchase_price') or 0))
            mrp_raw = request.data.get('mrp')
            mrp = Decimal(str(mrp_raw)) if mrp_raw not in (None, '') else selling_price
            qty_raw = request.data.get('quantity')
            quantity = Decimal(str(qty_raw)) if qty_raw not in (None, '') else Decimal('1.000')
            gst_rate = Decimal(str(request.data.get('gst_rate') or 0))
            net_qty = Decimal(str(request.data.get('net_quantity') or 1))
        except (InvalidOperation, TypeError, ValueError):
            return Response({'error': 'Invalid numeric value in price, quantity, or GST rate.'}, status=status.HTTP_400_BAD_REQUEST)

        if not all(v.is_finite() for v in (selling_price, purchase_price, mrp, quantity, gst_rate, net_qty)):
            return Response({'error': 'Numeric fields must be finite.'}, status=status.HTTP_400_BAD_REQUEST)
        if selling_price <= Decimal('0.00'):
            return Response({'error': 'Selling price must be greater than ₹0.'}, status=status.HTTP_400_BAD_REQUEST)
        if purchase_price < Decimal('0.00') or mrp < Decimal('0.00') or quantity < Decimal('0.000') or gst_rate < Decimal('0.00'):
            return Response({'error': 'Prices, quantity, and GST rate cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)
        if mrp < selling_price:
            mrp = selling_price

        raw_expiry = str(request.data.get('expiry_date') or '').strip()
        expiry_date_obj = None
        if raw_expiry:
            expiry_date_obj = parse_indian_date(raw_expiry)
            if not expiry_date_obj:
                return Response({'error': 'Invalid expiry date format. Use YYYY-MM-DD or DD-MM-YYYY.'}, status=status.HTTP_400_BAD_REQUEST)

        unit = str(request.data.get('unit') or 'pcs').strip()[:20] or 'pcs'
        search_keywords = str(request.data.get('search_keywords') or '').strip()
        category_id = request.data.get('category_id')
        bin_barcode = str(request.data.get('bin_barcode') or '').strip()

        with transaction.atomic():
            if existing_product:
                product = existing_product
                updated_fields = []
                if name and product.sku_status == 'POS_ONLY' and name != product.name:
                    product.name = name
                    updated_fields.append('name')
                if mrp > Decimal('0.00') and mrp != product.mrp and product.sku_status == 'POS_ONLY':
                    product.mrp = mrp
                    updated_fields.append('mrp')
                if gst_rate != product.gst_rate and product.sku_status == 'POS_ONLY':
                    product.gst_rate = gst_rate
                    updated_fields.append('gst_rate')
                if search_keywords:
                    existing_kws = [k.strip() for k in (product.search_keywords or '').split(',') if k.strip()]
                    new_kws = [k.strip() for k in search_keywords.split(',') if k.strip()]
                    merged = []
                    seen = set()
                    for k in existing_kws + new_kws:
                        kl = k.lower()
                        if kl not in seen:
                            seen.add(kl)
                            merged.append(k)
                    product.search_keywords = ', '.join(merged)
                    updated_fields.append('search_keywords')
                if updated_fields:
                    product.save(update_fields=updated_fields)
                created_flag = False
            else:
                if category_id and str(category_id).isdigit():
                    category = Category.objects.filter(id=int(category_id)).first()
                else:
                    category = None
                if not category:
                    category, _ = Category.objects.get_or_create(
                        name='General & Counter',
                        defaults={'level': 'L1', 'display_order': 999},
                    )

                final_barcode = clean_barcode or Product.generate_loose_barcode()
                is_loose = bool(request.data.get('is_loose_item', False)) or unit.lower() in ('kg', 'g', 'l', 'ml')
                product = Product.objects.create(
                    category=category,
                    name=name[:200],
                    mrp=mrp.quantize(Decimal('0.01')),
                    net_quantity=max(Decimal('0.01'), net_qty.quantize(Decimal('0.01'))),
                    unit=unit,
                    gst_rate=gst_rate.quantize(Decimal('0.01')),
                    search_keywords=search_keywords,
                    barcode=final_barcode,
                    sku=final_barcode,
                    sku_status='POS_ONLY',
                    is_active=True,
                    is_loose_item=is_loose,
                    submitted_by=request.user,
                    submitted_at=timezone.now(),
                )
                created_flag = True

            sp, _ = StoreProduct.objects.update_or_create(
                store=store,
                product=product,
                defaults={
                    'price': selling_price.quantize(Decimal('0.01')),
                    'is_active': True,
                    'expiry_date': expiry_date_obj,
                },
            )

            bin_obj = None
            if bin_barcode:
                bin_obj = Bin.resolve_from_barcode(store, bin_barcode)
            if not bin_obj:
                bin_obj = (
                    Bin.objects.filter(shelf__rack__zone__store=store)
                    .exclude(shelf__rack__zone__code__iexact='DMG')
                    .order_by('id')
                    .first()
                )
            if not bin_obj:
                zone, _ = Zone.objects.get_or_create(store=store, code='POS', defaults={'name': 'Counter Zone'})
                rack, _ = Rack.objects.get_or_create(zone=zone, rack_number=1)
                shelf, _ = Shelf.objects.get_or_create(rack=rack, level=1, defaults={'shelf_code': 'S1'})
                bin_obj, _ = Bin.objects.get_or_create(shelf=shelf, bin_number=1)

            batch = None
            if quantity > Decimal('0.000'):
                batch_no = f"POS-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
                batch = InventoryBatch.objects.create(
                    product=product,
                    batch_number=batch_no,
                    purchase_price=purchase_price.quantize(Decimal('0.01')),
                    mrp=mrp.quantize(Decimal('0.01')),
                    expiry_date=expiry_date_obj,
                )
                inv = Inventory.objects.select_for_update().filter(
                    store=store, product=product, bin=bin_obj, batch=batch
                ).first()
                if not inv:
                    inv = Inventory.objects.create(
                        store=store,
                        product=product,
                        batch=batch,
                        bin=bin_obj,
                        on_hand=Decimal('0.000'),
                    )
                inv.on_hand += quantity.quantize(Decimal('0.001'))
                inv.save(update_fields=['on_hand'])

                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='INBOUND',
                    quantity=quantity.quantize(Decimal('0.001')),
                    reference_id=f'QUICK_POS_{batch_no}',
                    performed_by=request.user,
                )
                InboundLog.objects.create(
                    store=store,
                    product=product,
                    bin_location=bin_obj,
                    quantity=quantity.quantize(Decimal('0.001')),
                    total_price=(purchase_price * quantity).quantize(Decimal('0.01')),
                    per_piece_price=purchase_price.quantize(Decimal('0.01')),
                    mrp=mrp.quantize(Decimal('0.01')),
                    expiry_date=expiry_date_obj,
                    performed_by=request.user,
                )

        pos_payload = build_pos_product_payload(product, store, raw_barcode=product.barcode)
        if pos_payload is not None:
            pos_payload['cost_price'] = float(purchase_price.quantize(Decimal('0.01')))
        if quantity > Decimal('0.000'):
            action_msg = f"{'Added' if created_flag else 'Updated'} POS item: {product.name} (Stock +{float(quantity):g})"
        else:
            action_msg = f"{'Registered' if created_flag else 'Updated'} POS item: {product.name} (Ready for Inbound)"
        return Response(
            {
                'message': action_msg,
                'created': created_flag,
                'barcode': product.barcode,
                'product': pos_payload,
                'search_keywords': product.search_keywords or '',
                'sku_status': product.sku_status,
            },
            status=status.HTTP_201_CREATED if created_flag else status.HTTP_200_OK,
        )

    @action(detail=False, methods=['post'])
    def inbound(self, request):
        from .services import process_inbound_receiving
        from warehouse.models import Store
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        req_store = Store.objects.filter(id=sid).first()
        result, error, status_code = process_inbound_receiving(request.user, request.data, store=req_store)
        if error:
            return Response({'error': error}, status=status_code)
        return Response(result, status=status_code)


    @action(detail=False, methods=['get'])
    def check_barcode(self, request):
        from warehouse.models import Store
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({'error': 'No active store found in the system.'}, status=status.HTTP_400_BAD_REQUEST)
        
        barcode = request.query_params.get('barcode') or request.query_params.get('sku')
        if not barcode:
            return Response({'error': 'Barcode or SKU required.'}, status=status.HTTP_400_BAD_REQUEST)
            
        from catalog.barcode_services import find_product_by_barcode
        scanned_product = find_product_by_barcode(barcode)
        if not scanned_product:
            return Response({'error': f'Product not found with barcode/SKU "{barcode}".', 'found': False}, status=status.HTTP_404_NOT_FOUND)
            
        is_child_variant = False
        target_prod = scanned_product
        is_loose_variant = False
        loose_ratio = Decimal('1.000')

        # Check if scanned product has its own physical inventory in this store
        has_own_inventory = Inventory.objects.filter(store=store, product=scanned_product).exists()
        
        # Check if this product is a pack variant of a loose/bulk commodity
        parent = getattr(scanned_product, 'parent_product', None)
        is_loose_parent = bool(parent and (getattr(parent, 'is_loose_item', False) or getattr(scanned_product, 'is_loose_item', False)))

        if not has_own_inventory and is_loose_parent:
            # It's a loose pack variant backed by the master bulk commodity sack
            target_prod = parent
            is_child_variant = True
            is_loose_variant = True
            from inventory.services import get_product_weight_ratio
            loose_ratio, _ = get_product_weight_ratio(scanned_product)
        else:
            # Standalone product or packaged variant: target scanned product directly
            target_prod = scanned_product
            is_child_variant = False
            is_loose_variant = False

        inventories = list(Inventory.objects.filter(
            store=store, 
            product=target_prod
        ).select_related('product', 'bin', 'batch'))
        
        # Valid physical inventories must be assigned to an active shelf bin or hold actual physical stock
        valid_inventories = [i for i in inventories if i.bin is not None or (i.on_hand and i.on_hand > Decimal('0.000'))]

        if not valid_inventories:
            return Response({
                'error': f'Product "{scanned_product.name}" is registered in Master Catalog, but has not been inbound to this store yet. Please receive stock in the "Inbound" tab first with a Shelf Bin.',
                'found': True,
                'in_catalog': True,
                'in_inventory': False,
                'product': {
                    'id': scanned_product.id,
                    'name': scanned_product.name,
                    'sku': scanned_product.sku or scanned_product.barcode or f'PROD-{scanned_product.id}',
                    'barcode': scanned_product.barcode or '',
                    'mrp': str(scanned_product.mrp) if scanned_product.mrp else '0.00'
                }
            }, status=status.HTTP_404_NOT_FOUND)

        inventories = valid_inventories
            
        # Auto-heal: Deduplicate identical items in the same bin (created by older bugs)
        product_map = {}
        unique_inventories = []
        for inv in inventories:
            key = (inv.bin_id, inv.batch_id)
            if key not in product_map:
                product_map[key] = inv
                unique_inventories.append(inv)
            else:
                first_inv = product_map[key]
                first_inv.on_hand += inv.on_hand
                first_inv.reserved += inv.reserved
                first_inv.quarantined += inv.quarantined
                first_inv.save()
                StockMovement.objects.filter(inventory=inv).update(inventory=first_inv)
                inv.delete()
                
        inventories = unique_inventories
        first_inv = inventories[0]
        
        active_inventories = [i for i in inventories if i.bin is not None or i.on_hand > 0]
        if not active_inventories:
            active_inventories = [first_inv]

        # Fix: Define display_prod BEFORE constructing bins to avoid UnboundLocalError
        display_prod = scanned_product if scanned_product else first_inv.product

        bins = [{
            'id': i.id,
            'bin_barcode': i.bin.barcode if i.bin else 'UNASSIGNED',
            'batch_number': i.batch.batch_number if i.batch else None,
            'batch_mrp': str(i.batch.mrp) if (i.batch and i.batch.mrp) else (str(display_prod.mrp) if display_prod.mrp else '0.00'),
            'batch_expiry': str(i.batch.expiry_date) if (i.batch and i.batch.expiry_date) else None,
            'on_hand': i.on_hand,
            'reserved': i.reserved,
            'quarantined': i.quarantined,
            'available': i.available
        } for i in active_inventories]
        
        if is_loose_variant:
            from inventory.services import get_available_stock
            avail_stock = get_available_stock(display_prod, store=store)
            total_on_hand = avail_stock
        else:
            avail_stock = sum(i.available for i in inventories)
            total_on_hand = sum(i.on_hand for i in inventories)

        from django.db.models import F
        from inventory.models import InventoryBatch
        batches_qs = InventoryBatch.objects.filter(product=target_prod).order_by(
            F('expiry_date').asc(nulls_last=True), 'id'
        )
        batches_list = []
        for b in batches_qs:
            b_invs = [inv for inv in inventories if inv.batch_id == b.id]
            b_stock = sum(inv.on_hand for inv in b_invs)
            if b_stock <= Decimal('0.000'):
                continue
            batches_list.append({
                'id': b.id,
                'batch_number': b.batch_number,
                'mrp': str(b.mrp or display_prod.mrp or '0.00'),
                'purchase_price': str(b.purchase_price or '0.00'),
                'expiry_date': str(b.expiry_date) if b.expiry_date else None,
                'manufacture_date': str(b.manufacture_date) if b.manufacture_date else None,
                'stock': float(b_stock)
            })
            
        return Response({
            'found': True,
            'id': first_inv.id,
            'on_hand': total_on_hand,
            'reserved': sum(i.reserved for i in inventories),
            'quarantined': sum(i.quarantined for i in inventories),
            'available': avail_stock,
            'stock_unit': target_prod.unit or 'pcs',
            'bin_barcode': bins[0]['bin_barcode'] if bins else 'UNASSIGNED',
            'bins': bins,
            'batches': batches_list,
            'is_loose_variant': is_loose_variant,
            'loose_ratio': float(loose_ratio),
            'parent_name': target_prod.name if is_loose_variant else None,
            'parent_weight': target_prod.weight if is_loose_variant else None,
            'product': {
                'id': display_prod.id,
                'name': display_prod.name,
                'sku': display_prod.sku or display_prod.barcode,
                'barcode': display_prod.barcode,
                'mrp': str(display_prod.mrp),
                'weight': display_prod.weight,
                'is_loose_item': bool(getattr(display_prod, 'is_loose_item', False) or (parent and getattr(parent, 'is_loose_item', False))),
                'image': request.build_absolute_uri((getattr(display_prod, 'effective_image', None) or display_prod.image_primary).url) if (getattr(display_prod, 'effective_image', None) or display_prod.image_primary) else None,
            }
        })

    @action(detail=False, methods=['get'])
    def check_bin(self, request):
        from warehouse.models import Store, Bin
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=sid).first()
        if not store:
            return Response({'error': 'No active store found in the system.'}, status=status.HTTP_400_BAD_REQUEST)
        
        bin_barcode = request.query_params.get('bin_barcode')
        if not bin_barcode:
            return Response({'error': 'Bin Barcode required.'}, status=status.HTTP_400_BAD_REQUEST)
            
        bin_barcode = bin_barcode.strip().upper()
        
        from warehouse.models import Bin
        bin_obj = Bin.resolve_from_barcode(store, bin_barcode)
        if not bin_obj:
            return Response({'error': 'Bin does not exist in the system.'}, status=status.HTTP_404_NOT_FOUND)

        try:
            items = Inventory.objects.filter(
                store=store,
                bin=bin_obj,
                on_hand__gt=0
            ).select_related('product', 'batch')
        except ValueError:
            return Response({'error': 'Invalid bin barcode format.'}, status=status.HTTP_400_BAD_REQUEST)
        
        if not items.exists():
            return Response({
                'found': True,
                'bin_barcode': bin_barcode,
                'items': []
            })
            
        # Consolidate by product so staff sees clean, unique products without duplicate rows
        product_map = {}
        for inv in items:
            p_id = inv.product_id
            img = getattr(inv.product, 'effective_image', None) or inv.product.image_primary
            if p_id not in product_map:
                product_map[p_id] = {
                    'id': inv.id,
                    'on_hand': inv.on_hand,
                    'available': inv.available,
                    'reserved': inv.reserved,
                    'quarantined': inv.quarantined,
                    'product_id': inv.product.id,
                    'product_name': inv.product.name,
                    'product_sku': inv.product.sku or inv.product.barcode,
                    'product_barcode': inv.product.barcode,
                    'mrp': str(inv.product.mrp),
                    'product_weight': inv.product.weight,
                    'product_image': request.build_absolute_uri(img.url) if img else None,
                    'batch_number': inv.batch.batch_number if inv.batch else None,
                }
            else:
                product_map[p_id]['on_hand'] += inv.on_hand
                product_map[p_id]['available'] += inv.available
                product_map[p_id]['reserved'] += inv.reserved
                product_map[p_id]['quarantined'] += inv.quarantined
            
        return Response({
            'found': True,
            'bin_barcode': bin_barcode,
            'items': list(product_map.values())
        })

    @action(detail=True, methods=['post'])
    def adjust(self, request, pk=None):
        action_type = request.data.get('action') # ADD_STOCK, REDUCE_STOCK, DAMAGE, MOVE_BIN
        try:
            quantity = Decimal(str(request.data.get('quantity', 0)))
        except (TypeError, ValueError, InvalidOperation):
            return Response({'error': 'quantity must be a valid number.'}, status=status.HTTP_400_BAD_REQUEST)
        new_bin = request.data.get('bin_barcode')
        
        from django.db import transaction
        from warehouse.models import Bin
        
        with transaction.atomic():
            # Refresh from DB with lock to prevent race conditions
            try:
                inventory = Inventory.objects.select_for_update().get(pk=pk)
            except Inventory.DoesNotExist:
                return Response({'error': 'Inventory item not found.'}, status=status.HTTP_404_NOT_FOUND)

            if not user_can_access_store(request.user, inventory.store_id):
                return Response({'error': 'Unauthorized: Inventory item belongs to another store.'}, status=status.HTTP_403_FORBIDDEN)

            store = getattr(inventory, 'store', None)
            if not store:
                return Response({'error': 'No active store for this user or inventory item.'}, status=status.HTTP_400_BAD_REQUEST)

            def _allocate_bin_batches(qty_needed):
                """Span sibling batches in the same bin when check_bin consolidated batches into one row."""
                if qty_needed <= Decimal('0.000'):
                    return None
                if qty_needed <= inventory.available:
                    return [(inventory, qty_needed)]
                if inventory.bin_id is None:
                    return None
                siblings = list(
                    Inventory.objects.select_for_update(of=('self',))
                    .filter(store=store, product=inventory.product, bin=inventory.bin)
                    .exclude(pk=inventory.pk)
                    .order_by('batch__expiry_date', 'id')
                )
                pool = [inventory] + siblings
                if qty_needed > sum((src.available for src in pool), Decimal('0.000')):
                    return None
                allocs = []
                remaining = qty_needed
                for src in pool:
                    if remaining <= Decimal('0.000'):
                        break
                    take = min(src.available, remaining)
                    if take > Decimal('0.000'):
                        allocs.append((src, take))
                        remaining -= take
                return allocs

            if action_type == 'ADD_STOCK':
                if quantity <= 0: return Response({'error': 'Invalid quantity'}, status=status.HTTP_400_BAD_REQUEST)
                if not inventory.bin:
                    return Response({'error': 'Assign a valid shelf bin before adding stock.'}, status=status.HTTP_400_BAD_REQUEST)
                inventory.on_hand += quantity
                if getattr(inventory.bin.shelf.rack.zone, 'code', '').upper() == 'DMG':
                    inventory.quarantined += quantity
                StockMovement.objects.create(
                    inventory=inventory, movement_type='ADJUSTMENT', quantity=quantity,
                    reference_id='STORE_ADJUST_ADD', performed_by=request.user
                )
            elif action_type in ['REDUCE_STOCK', 'DAMAGE', 'EXPIRED', 'QUALITY_ISSUE', 'LOST_OTHER']:
                allocations = _allocate_bin_batches(quantity)
                if not allocations:
                    return Response({'error': 'Invalid quantity or insufficient available stock.'}, status=status.HTTP_400_BAD_REQUEST)
                mv_type = 'DAMAGE' if action_type in ['DAMAGE', 'EXPIRED', 'QUALITY_ISSUE'] else 'ADJUSTMENT'
                ref_prefix = (
                    'STORE_ADJUST_REDUCE_BIN' if action_type == 'REDUCE_STOCK'
                    else f'STORE_{action_type}_BIN'
                )
                for src_inv, qty_taken in allocations:
                    bin_barcode_ref = src_inv.bin.barcode if src_inv.bin else 'UNASSIGNED'
                    src_inv.on_hand -= qty_taken
                    if src_inv.on_hand == Decimal('0.000') and src_inv.reserved == Decimal('0.000') and src_inv.quarantined == Decimal('0.000'):
                        src_inv.bin = None
                    if src_inv.pk != inventory.pk:
                        src_inv.save()
                    StockMovement.objects.create(
                        inventory=src_inv, movement_type=mv_type, quantity=-qty_taken,
                        reference_id=f'{ref_prefix}_{bin_barcode_ref}', performed_by=request.user
                    )
            elif action_type == 'FOUND':
                if quantity <= 0: return Response({'error': 'Invalid quantity'}, status=status.HTTP_400_BAD_REQUEST)
                if not inventory.bin:
                    return Response({'error': 'Cannot record FOUND stock without a shelf bin.'}, status=status.HTTP_400_BAD_REQUEST)
                bin_barcode_ref = inventory.bin.barcode if inventory.bin else 'UNASSIGNED'
                inventory.on_hand += quantity
                if getattr(inventory.bin.shelf.rack.zone, 'code', '').upper() == 'DMG':
                    inventory.quarantined += quantity
                StockMovement.objects.create(
                    inventory=inventory, movement_type='ADJUSTMENT', quantity=quantity,
                    reference_id=f'STORE_FOUND_BIN_{bin_barcode_ref}', performed_by=request.user
                )
            elif action_type == 'CYCLE_COUNT_EXACT':
                if quantity < 0: return Response({'error': 'Invalid quantity'}, status=status.HTTP_400_BAD_REQUEST)
                is_dmg_bin = bool(inventory.bin and getattr(inventory.bin.shelf.rack.zone, 'code', '').upper() == 'DMG')
                min_locked = inventory.reserved if is_dmg_bin else (inventory.reserved + inventory.quarantined)
                if quantity < min_locked:
                    return Response({'error': f'Count cannot be less than reserved + quarantined units ({min_locked})'}, status=status.HTTP_400_BAD_REQUEST)
                
                # Check if a bin was specified in the payload (e.g. for unassigned items or new shelf placement)
                new_bin_code = request.data.get('bin_barcode')
                merged_target_inv = None
                if new_bin_code:
                    from warehouse.models import Bin
                    bin_obj = Bin.resolve_from_barcode(store, str(new_bin_code).strip().upper())
                    if bin_obj:
                        is_dmg_bin = (getattr(bin_obj.shelf.rack.zone, 'code', '').upper() == 'DMG')
                        existing_target = (
                            Inventory.objects.select_for_update()
                            .filter(store=store, product=inventory.product, batch=inventory.batch, bin=bin_obj)
                            .exclude(id=inventory.id)
                            .first()
                        )
                        if existing_target:
                            merged_target_inv = existing_target
                        else:
                            inventory.bin = bin_obj
                    else:
                        return Response({'error': f'Bin {new_bin_code} does not exist in store.'}, status=status.HTTP_400_BAD_REQUEST)
                
                if merged_target_inv:
                    difference = quantity - merged_target_inv.on_hand
                    merged_target_inv.on_hand += inventory.on_hand
                    merged_target_inv.reserved += inventory.reserved
                    merged_target_inv.quarantined += inventory.quarantined
                    merged_target_inv.on_hand = quantity
                    if is_dmg_bin:
                        merged_target_inv.quarantined = quantity
                    merged_target_inv.save()
                    inventory.on_hand = Decimal('0.000')
                    inventory.reserved = Decimal('0.000')
                    inventory.quarantined = Decimal('0.000')
                    inventory.bin = None
                    bin_barcode_ref = merged_target_inv.bin.barcode if merged_target_inv.bin else 'UNASSIGNED'
                    if difference != 0 or quantity == Decimal('0.000'):
                        StockMovement.objects.create(
                            inventory=merged_target_inv, movement_type='ADJUSTMENT', quantity=difference,
                            reference_id=f'STORE_CYCLE_COUNT_BIN_{bin_barcode_ref}', performed_by=request.user
                        )
                else:
                    difference = quantity - inventory.on_hand
                    inventory.on_hand = quantity
                    if is_dmg_bin:
                        inventory.quarantined = quantity
                    bin_barcode_ref = inventory.bin.barcode if inventory.bin else 'UNASSIGNED'
                    
                    # Auto-release bin when counted to 0 so the bin is freed up for new stock
                    if quantity == Decimal('0.000') and inventory.reserved == Decimal('0.000') and inventory.quarantined == Decimal('0.000'):
                        inventory.bin = None
                    
                    if difference != 0 or quantity == Decimal('0.000'):
                        StockMovement.objects.create(
                            inventory=inventory, movement_type='ADJUSTMENT', quantity=difference,
                            reference_id=f'STORE_CYCLE_COUNT_BIN_{bin_barcode_ref}', performed_by=request.user
                        )

                # Ensure StoreProduct mapping exists without leaking non-LIVE SKUs
                from catalog.models import StoreProduct
                StoreProduct.objects.get_or_create(
                    store=store,
                    product=inventory.product,
                    defaults={
                        'is_active': bool(inventory.product.sku_status == 'LIVE' and inventory.product.is_active),
                        'price': inventory.product.mrp,
                    }
                )
            elif action_type == 'MOVE_BIN':
                allocations = _allocate_bin_batches(quantity)
                if not allocations:
                    return Response({'error': 'Invalid quantity to move.'}, status=status.HTTP_400_BAD_REQUEST)
                new_bin_clean = str(new_bin or '').strip().upper()
                bin_obj = Bin.resolve_from_barcode(store, new_bin_clean) if new_bin_clean else None
                if not bin_obj and new_bin_clean.isdigit():
                    bin_obj = Bin.objects.filter(id=int(new_bin_clean), shelf__rack__zone__store=store).first()
                if not bin_obj:
                    return Response({'error': f'Bin {new_bin_clean} does not exist in store.'}, status=status.HTTP_404_NOT_FOUND)
                if inventory.bin_id == bin_obj.id:
                    return Response({'error': 'Source and target bins are identical.'}, status=status.HTTP_400_BAD_REQUEST)

                target_is_dmg = (getattr(bin_obj.shelf.rack.zone, 'code', '').upper() == 'DMG')
                for src_inv, qty_moved in allocations:
                    if src_inv.bin_id == bin_obj.id:
                        continue
                    target_inv = Inventory.objects.select_for_update().filter(
                        store=store,
                        product=src_inv.product,
                        batch=src_inv.batch,
                        bin=bin_obj
                    ).first()

                    if not target_inv:
                        target_inv = Inventory.objects.create(
                            store=store,
                            product=src_inv.product,
                            batch=src_inv.batch,
                            vendor=src_inv.vendor,
                            bin=bin_obj,
                            on_hand=Decimal('0.000'),
                            quarantined=Decimal('0.000'),
                        )

                    source_bin_ref = src_inv.bin.barcode if src_inv.bin else 'UNASSIGNED'
                    src_inv.on_hand -= qty_moved
                    if src_inv.on_hand == Decimal('0.000') and src_inv.reserved == Decimal('0.000') and src_inv.quarantined == Decimal('0.000'):
                        src_inv.bin = None
                    if src_inv.pk != inventory.pk:
                        src_inv.save()
                    target_inv.on_hand += qty_moved
                    if target_is_dmg:
                        target_inv.quarantined = (target_inv.quarantined or Decimal('0.000')) + qty_moved
                        target_inv.save(update_fields=['on_hand', 'quarantined'])
                    else:
                        target_inv.save(update_fields=['on_hand'])

                    StockMovement.objects.create(
                        inventory=src_inv, movement_type='ADJUSTMENT', quantity=-qty_moved,
                        reference_id=f'STORE_MOVE_OUT_TO_{bin_obj.barcode}_FROM_{source_bin_ref}', performed_by=request.user
                    )
                    StockMovement.objects.create(
                        inventory=target_inv, movement_type='ADJUSTMENT', quantity=qty_moved,
                        reference_id=f'STORE_MOVE_IN_TO_{bin_obj.barcode}_FROM_{source_bin_ref}', performed_by=request.user
                    )
            else:
                return Response({'error': 'Invalid action type'}, status=status.HTTP_400_BAD_REQUEST)
                
            inventory.save()
            
        return Response({'message': 'Adjustment successful'})

class StockMovementViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = StockMovementSerializer
    permission_classes = [IsPickerOrWarehouse]

    def get_queryset(self):
        qs = StockMovement.objects.select_related(
            'inventory', 'inventory__product', 'inventory__store', 'inventory__bin', 'performed_by'
        ).order_by('-id')
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(inventory__store_id=sid)
        return qs

    def list(self, request, *args, **kwargs):
        # Fast bounded list when pagination is not configured on this ViewSet
        qs = self.filter_queryset(self.get_queryset())
        try:
            limit = int(request.query_params.get('page_size') or request.query_params.get('limit') or 150)
            limit = max(1, min(limit, 500))
        except (TypeError, ValueError):
            limit = 150
        serializer = self.get_serializer(qs[:limit], many=True)
        return Response(serializer.data)

class CycleCountViewSet(viewsets.ModelViewSet):
    serializer_class = CycleCountSerializer
    permission_classes = [IsPickerOrWarehouse]

    def get_queryset(self):
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        qs = CycleCount.objects.all().order_by('-id')
        if sid:
            qs = qs.filter(store_id=sid)
        return qs

class CycleCountItemViewSet(viewsets.ModelViewSet):
    serializer_class = CycleCountItemSerializer
    permission_classes = [IsPickerOrWarehouse]

    def get_queryset(self):
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        qs = CycleCountItem.objects.all().order_by('-id')
        if sid:
            qs = qs.filter(inventory__store_id=sid)
        return qs

    @action(detail=True, methods=['post'])
    def commit_count(self, request, pk=None):
        from django.db import transaction
        counted = request.data.get('counted_quantity')
        if counted is None:
            return Response({'error': 'counted_quantity is required'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            counted_qty = Decimal(str(counted))
        except (TypeError, ValueError, InvalidOperation):
            return Response({'error': 'counted_quantity must be a valid decimal number'}, status=status.HTTP_400_BAD_REQUEST)
        if counted_qty < Decimal('0.000'):
            return Response({'error': 'counted_quantity cannot be negative'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            item = CycleCountItem.objects.select_for_update().get(pk=self.get_object().pk)
            if not user_can_access_store(request.user, item.inventory.store_id):
                return Response({'error': 'Unauthorized for this store.'}, status=status.HTTP_403_FORBIDDEN)
            if item.status == 'COUNTED':
                return Response({'error': 'Cycle count item has already been committed.'}, status=status.HTTP_400_BAD_REQUEST)

            inventory = Inventory.objects.select_for_update().get(pk=item.inventory_id)
            is_dmg_bin = bool(inventory.bin and getattr(inventory.bin.shelf.rack.zone, 'code', '').upper() == 'DMG')
            min_locked = inventory.reserved if is_dmg_bin else (inventory.reserved + inventory.quarantined)
            if counted_qty < min_locked:
                return Response({'error': f'Counted quantity ({counted_qty}) cannot be less than reserved/quarantined units ({min_locked}).'}, status=status.HTTP_400_BAD_REQUEST)

            item.counted_quantity = counted_qty
            item.status = 'COUNTED'
            item.save()

            live_on_hand = inventory.on_hand
            variance = counted_qty - live_on_hand
            bin_barcode_ref = inventory.bin.barcode if inventory.bin else 'UNASSIGNED'

            if variance != 0:
                inventory.on_hand += variance
            if is_dmg_bin:
                inventory.quarantined = counted_qty

            if inventory.on_hand == Decimal('0.000') and inventory.reserved == Decimal('0.000') and inventory.quarantined == Decimal('0.000'):
                inventory.bin = None

            inventory.save()

            StockMovement.objects.create(
                inventory=inventory,
                movement_type='ADJUSTMENT',
                quantity=variance,
                reference_id=f'CYCLE_COUNT_{item.cycle_count.id}_BIN_{bin_barcode_ref}',
                performed_by=request.user
            )

            # Update parent CycleCount status if all items counted
            cc = item.cycle_count
            if cc and not cc.items.exclude(status='COUNTED').exists():
                cc.status = 'COMPLETED'
                cc.save(update_fields=['status'])

        return Response(CycleCountItemSerializer(item).data)
