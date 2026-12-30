from decimal import Decimal

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response

from exidash_backend.pagination import AdminPagination
from orders.models import OrderItem, CustomerReturnExchange
from catalog.models import Product, StoreProduct, GS1MasterProduct, SKUAuditLog
from inventory.models import Inventory, InventoryBatch, InboundLog, StockMovement
from warehouse.models import Store, Bin
from core.admin_serializers import AdminProductWorkflowSerializer, AdminSKUAuditLogSerializer
from core.permissions import (
    IsSuperAdminOrAdmin,
    IsStaffOrAdmin,
    IsCentralCatalogWriteOrReadOnly,
    IsCentralCatalogManagerOrReadOnly,
)
from core.utils.stores import (
    resolve_authorized_store_id,
    user_can_access_store,
    get_user_allowed_store_ids,
    is_global_admin,
)

from .catalog import _filter_admin_product_queryset


class AdminProductViewSet(viewsets.ModelViewSet):
    permission_classes = [IsCentralCatalogWriteOrReadOnly]
    queryset = (
        Product.objects.all()
        .select_related('category', 'brand', 'gs1_record', 'submitted_by', 'verified_by', 'published_by')
        .prefetch_related('gs1_record__sections', 'store_products', 'store_products__store')
        .order_by('-id')
    )
    serializer_class = AdminProductWorkflowSerializer
    pagination_class = AdminPagination

    def get_queryset(self):
        from core.utils.tenant_scope import filter_queryset_by_tenant
        qs = filter_queryset_by_tenant(self.queryset.all(), self.request)
        return _filter_admin_product_queryset(qs, self.request.query_params)

    def perform_create(self, serializer):
        from core.utils.tenant_scope import resolve_create_tenant
        serializer.save(tenant=resolve_create_tenant(self.request))

    @action(detail=False, methods=['get'])
    def search_analytics(self, request):
        """
        Returns top customer search trends and zero-result search gap discoveries.
        """
        from catalog.models import SearchQuery, ZeroSearchResult
        top_searches = list(
            SearchQuery.objects.order_by('-count', '-last_searched')[:30]
            .values('id', 'query', 'count', 'last_searched')
        )
        zero_searches = list(
            ZeroSearchResult.objects.order_by('-count', '-last_searched')[:30]
            .values('id', 'query', 'count', 'last_searched', 'store__name')
        )
        return Response({
            'top_searches': top_searches,
            'zero_searches': zero_searches,
            'total_tracked_queries': SearchQuery.objects.count(),
            'total_zero_queries': ZeroSearchResult.objects.count(),
        })

    def _apply_store_retail_payload(self, instance, serializer, is_create=False):
        from decimal import Decimal
        from warehouse.models import Store, Bin
        from catalog.models import StoreProduct
        from inventory.models import Inventory, InventoryBatch, StockMovement

        is_rec = getattr(serializer, '_is_recommended', None)
        retail = getattr(serializer, '_retail_store_payload', {}) or {}
        effective_active = (instance.sku_status in ('LIVE', 'POS_ONLY') and bool(instance.is_active))
        if not effective_active:
            StoreProduct.objects.filter(product=instance, is_active=True).update(is_active=False)

        selling_price = retail.get('selling_price')
        purchase_price = retail.get('purchase_price')
        stock_unit = retail.get('stock_unit', '')
        reorder_level = retail.get('reorder_level')
        target_store_id = retail.get('store_id') or retail.get('warehouse_id')
        initial_stock = retail.get('initial_stock')

        resolved_price = Decimal(str(selling_price)) if selling_price not in (None, '') else (instance.mrp or Decimal('0.00'))
        resolved_pp = Decimal(str(purchase_price)) if purchase_price not in (None, '') else None
        resolved_reorder = int(reorder_level) if reorder_level not in (None, '') else 0

        can_price_all_stores = is_global_admin(self.request.user)
        if target_store_id:
            if not can_price_all_stores and not user_can_access_store(self.request.user, target_store_id):
                stores_qs = Store.objects.none()
            else:
                stores_qs = Store.objects.filter(id=target_store_id)
        elif not can_price_all_stores:
            allowed = get_user_allowed_store_ids(self.request.user)
            stores_qs = Store.objects.filter(id__in=allowed) if allowed else Store.objects.none()
        else:
            stores_qs = Store.objects.filter(is_active=True)

        for store in stores_qs:
            defaults = {
                'price': resolved_price,
                'is_active': effective_active,
                'is_recommended': bool(is_rec),
            }
            if resolved_pp is not None:
                defaults['purchase_price'] = resolved_pp
            if stock_unit:
                defaults['stock_unit'] = str(stock_unit).strip()
            if reorder_level not in (None, ''):
                defaults['reorder_level'] = resolved_reorder

            sp, created_sp = StoreProduct.objects.get_or_create(
                store=store,
                product=instance,
                defaults=defaults,
            )
            if not created_sp and (not is_create or retail):
                sp_changed = []
                if selling_price not in (None, ''):
                    sp.price = resolved_price
                    sp_changed.append('price')
                if resolved_pp is not None:
                    sp.purchase_price = resolved_pp
                    sp_changed.append('purchase_price')
                if stock_unit:
                    sp.stock_unit = str(stock_unit).strip()
                    sp_changed.append('stock_unit')
                if reorder_level not in (None, ''):
                    sp.reorder_level = resolved_reorder
                    sp_changed.append('reorder_level')
                if getattr(serializer, '_is_recommended', None) is not None:
                    sp.is_recommended = is_rec
                    sp_changed.append('is_recommended')
                if sp.is_active != effective_active:
                    sp.is_active = effective_active
                    sp_changed.append('is_active')
                if sp_changed:
                    sp.save(update_fields=sp_changed)

        # Optional initial stock seeding when a target warehouse/store & qty > 0 are provided on SKU creation
        if is_create and target_store_id and initial_stock not in (None, '', 0, '0'):
            try:
                qty_int = int(initial_stock)
            except (ValueError, TypeError):
                qty_int = 0
            if qty_int > 0:
                store_obj = Store.objects.filter(id=target_store_id).first()
                bin_obj = Bin.objects.filter(shelf__rack__zone__store=store_obj).first() if store_obj else None
                if store_obj:
                    batch = InventoryBatch.objects.create(
                        product=instance,
                        batch_number=f"INIT-{instance.id}-{timezone.now().strftime('%Y%m%d%H%M%S')}",
                        purchase_price=resolved_pp or Decimal('0.00'),
                        mrp=instance.mrp or resolved_price,
                    )
                    inv = Inventory.objects.create(
                        store=store_obj,
                        product=instance,
                        bin=bin_obj,
                        batch=batch,
                        on_hand=qty_int,
                    )
                    StockMovement.objects.create(
                        inventory=inv,
                        movement_type='INBOUND',
                        quantity=qty_int,
                        reference_id=f'SKU_INIT_{instance.id}',
                        performed_by=self.request.user if self.request.user.is_authenticated else None,
                    )

    def perform_create(self, serializer):
        instance = serializer.save()
        if instance.gs1_record_id and not instance.image_primary:
            from catalog.bulk_io import _attach_product_image_from_url
            from catalog.gs1_service import extract_sku_defaults_from_fmcg
            defaults = extract_sku_defaults_from_fmcg(instance.gs1_record)
            if defaults.get('image_url'):
                _attach_product_image_from_url(instance, defaults['image_url'])
        self._apply_store_retail_payload(instance, serializer, is_create=True)
        SKUAuditLog.objects.create(
            product=instance,
            action='CREATED',
            from_status='',
            to_status=instance.sku_status,
            performed_by=self.request.user if self.request.user.is_authenticated else None,
            notes="SKU created via Admin Console",
        )
        if getattr(instance, 'is_loose_item', False) or instance.variants.exists():
            from catalog.pricing_services import propagate_parent_mrp_to_variants
            propagate_parent_mrp_to_variants(instance)

    def perform_update(self, serializer):
        prev_status = serializer.instance.sku_status
        instance = serializer.save()
        self._apply_store_retail_payload(instance, serializer, is_create=False)
        SKUAuditLog.objects.create(
            product=instance,
            action='UPDATED',
            from_status=prev_status,
            to_status=instance.sku_status,
            performed_by=self.request.user if self.request.user.is_authenticated else None,
            notes="SKU updated via Admin Console",
        )
        if getattr(instance, 'is_loose_item', False) or instance.variants.exists():
            from catalog.pricing_services import propagate_parent_mrp_to_variants
            propagate_parent_mrp_to_variants(instance)

    @action(detail=True, methods=['delete', 'post'])
    def delete_variant(self, request, pk=None):
        """
        Deletes a specific child variant of this parent product.
        """
        parent = self.get_object()
        variant_id = request.query_params.get('variant_id') or request.data.get('variant_id')
        if not variant_id:
            return Response({'error': 'variant_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        child = Product.objects.filter(id=variant_id, parent_product=parent).first()
        if not child:
            return Response({'error': 'Variant not found on this product'}, status=status.HTTP_404_NOT_FOUND)
        
        # Check if variant was ever sold in an order
        from orders.models import OrderItem
        if OrderItem.objects.filter(product=child).exists():
            return Response(
                {'error': f"Cannot delete '{child.name}' because it has recorded order sales history. You can deactivate it instead."},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Clean up StoreProduct entries first
        from catalog.models import StoreProduct
        StoreProduct.objects.filter(product=child).delete()
        
        # Clean up primary photo if present
        try:
            if child.image_primary:
                child.image_primary.delete(save=False)
        except Exception:
            pass

        child_name = child.name
        child.delete()
        return Response({
            'status': 'success',
            'message': f"Variant '{child_name}' deleted successfully.",
            'variant_id': int(variant_id)
        })

    @action(detail=True, methods=['post'], url_path='add-variant')
    def add_variant(self, request, pk=None):
        """
        Manually add an individual custom variant (Color, Size, Pack Size, or Weight)
        to this master parent product.
        """
        parent = self.get_object()
        color = str(request.data.get('color', '')).strip()
        size = str(request.data.get('size', '')).strip()
        pack_size = str(request.data.get('pack_size', '')).strip()
        custom_label = str(request.data.get('variant_label', '')).strip()
        
        # Build variant label
        if color and size:
            v_label = f"{color} - {size}"
        elif size:
            v_label = size
        elif color:
            v_label = color
        elif pack_size:
            v_label = pack_size
        elif custom_label:
            v_label = custom_label
        else:
            v_label = str(request.data.get('name', '')).strip() or "Standard"

        variant_name = request.data.get('name') or f"{parent.name} ({v_label})"
        
        try:
            mrp = float(request.data.get('mrp') or parent.mrp or 0.0)
        except (ValueError, TypeError):
            mrp = float(parent.mrp or 0.0)

        try:
            selling_price = float(request.data.get('selling_price') or mrp)
        except (ValueError, TypeError):
            selling_price = mrp

        try:
            net_quantity = float(request.data.get('net_quantity') or 1.0)
        except (ValueError, TypeError):
            net_quantity = 1.0

        unit = str(request.data.get('unit') or parent.unit or 'pcs').strip()

        barcode = str(request.data.get('barcode', '')).strip()
        if not barcode:
            barcode = Product.generate_loose_barcode()

        sku = str(request.data.get('sku', '')).strip() or barcode

        # Highlights
        highlights = dict(parent.highlights or {})
        if color:
            highlights['color'] = color
        if size:
            highlights['size'] = size
        if pack_size:
            highlights['pack_size'] = pack_size

        # Image
        image_file = request.FILES.get('image') or request.FILES.get('image_primary')

        # Ensure parent has a variant group
        if not parent.variant_group:
            parent.variant_group = f"group-{parent.id}"
            parent.save(update_fields=['variant_group'])

        child_sku_status = 'LIVE' if parent.sku_status == 'LIVE' else 'DRAFT'
        child_is_active = bool(child_sku_status == 'LIVE' and parent.is_active)

        child = Product.objects.create(
            parent_product=parent,
            variant_group=parent.variant_group,
            variant_label=v_label,
            variant_type=request.data.get('variant_type') or parent.variant_type or 'PACK_SIZE',
            variant_attributes={'color': color, 'size': size, 'pack_size': pack_size} if (color or size or pack_size) else {},
            name=variant_name,
            category=parent.category,
            brand=parent.brand,
            barcode=barcode,
            sku=sku,
            mrp=mrp,
            net_quantity=net_quantity,
            unit=unit,
            is_veg=parent.is_veg,
            is_food=parent.is_food,
            hsn_code=parent.hsn_code,
            sku_status=child_sku_status,
            is_active=child_is_active,
            image_primary=image_file or parent.image_primary,
            description=parent.description,
            shelf_life_value=parent.shelf_life_value,
            shelf_life_unit=parent.shelf_life_unit,
            is_loose_item=parent.is_loose_item,
            is_exchangeable=parent.is_exchangeable,
            policy_type=parent.policy_type,
            return_window_days=parent.return_window_days,
            highlights=highlights,
        )

        from warehouse.models import Store
        from catalog.models import StoreProduct
        discount_str = ""
        if mrp > 0 and selling_price < mrp:
            pct = round(((mrp - selling_price) / mrp) * 100)
            discount_str = f"{pct}% OFF" if pct > 0 else ""

        allowed_stores = Store.objects.filter(is_active=True)
        if not is_global_admin(request.user):
            allowed_ids = get_user_allowed_store_ids(request.user)
            allowed_stores = allowed_stores.filter(id__in=allowed_ids) if allowed_ids else Store.objects.none()
        for store in allowed_stores:
            StoreProduct.objects.create(
                store=store,
                product=child,
                is_active=child_is_active,
                price=selling_price,
                discount=discount_str,
            )

        return Response({
            'status': 'success',
            'message': f"Variant '{child.name}' added successfully.",
            'variant': {
                'id': child.id,
                'name': child.name,
                'variant_label': v_label,
                'weight': child.weight,
                'mrp': float(child.mrp),
                'price': float(selling_price),
                'barcode': child.barcode,
                'sku': child.sku,
                'highlights': child.highlights,
            }
        }, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'], url_path='variant-groups')
    def variant_groups(self, request):
        """
        Returns distinct existing variant groups and their SKU counts for auto-complete.
        """
        groups = (
            Product.objects.filter(variant_group__isnull=False)
            .exclude(variant_group='')
            .values('variant_group')
            .annotate(sku_count=Count('id'))
            .order_by('-sku_count')[:100]
        )
        return Response(list(groups))

    @action(detail=True, methods=['post'], url_path='sync-from-fmcg')
    def sync_from_fmcg(self, request, pk=None):
        """
        Syncs official FMCG base properties (FSSAI, HSN, Country of Origin, Shelf Life,
        Veg status, Ingredients, Manufacturer, Primary Photo) from linked FMCG Master
        record down to this SKU without overwriting custom store keywords or titles.
        """
        product = self.get_object()
        fmcg = getattr(product, 'gs1_record', None)
        if not fmcg and product.barcode:
            fmcg = GS1MasterProduct.objects.filter(gtin=product.barcode).first()
        if not fmcg:
            return Response({'error': 'No linked FMCG Master record found for this product.'}, status=status.HTTP_404_NOT_FOUND)

        from catalog.bulk_io import create_or_sync_sku_from_fmcg
        create_or_sync_sku_from_fmcg(fmcg, product=product, sync_image=True)
        return Response({
            'status': 'success',
            'message': f'Successfully synced compliance & master details from FMCG Master ({fmcg.gtin}).'
        })

    @action(detail=True, methods=['post'])
    def generate_loose_variants(self, request, pk=None):
        """Loose / weight-based billing belongs strictly to pos.PosItem, never Online SKU Catalog."""
        return Response(
            {
                'error': (
                    'Loose weight items are managed exclusively in POS & Loose Items (/api/pos/items/), '
                    'not Online SKU Catalog.'
                )
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    def destroy(self, request, *args, **kwargs):
        # 1. Role Permission: Only Admin, CEO, or Superuser can delete master catalog products
        user_role = getattr(request.user, 'role', '')
        if user_role not in ['ADMIN', 'CEO'] and not request.user.is_superuser:
            return Response(
                {"error": "Permission Denied: Only Admins and CEOs are authorized to delete products from Master Catalog."},
                status=status.HTTP_403_FORBIDDEN
            )

        product = self.get_object()

        # 2. Strict Safety Guard: check all operational tables across the system
        from inventory.models import Inventory, InventoryBatch, InboundLog
        from orders.models import OrderItem, PackageItem, ReturnTaskItem, CustomerReturnExchange, CartItem
        from catalog.models import StoreProduct

        reasons = []

        inv_count = Inventory.objects.filter(product=product).count()
        if inv_count > 0:
            reasons.append(f"{inv_count} store inventory record(s)")

        batch_count = InventoryBatch.objects.filter(product=product).count()
        if batch_count > 0:
            reasons.append(f"{batch_count} inventory batch(es)")

        inbound_count = InboundLog.objects.filter(product=product).count()
        if inbound_count > 0:
            reasons.append(f"{inbound_count} inbound receiving log(s)")

        store_prod_count = StoreProduct.objects.filter(product=product).count()
        if store_prod_count > 0:
            reasons.append(f"{store_prod_count} store pricing listing(s)")

        order_item_count = OrderItem.objects.filter(product=product).count()
        if order_item_count > 0:
            reasons.append(f"{order_item_count} order item record(s)")

        pkg_count = PackageItem.objects.filter(product=product).count()
        if pkg_count > 0:
            reasons.append(f"{pkg_count} warehouse package record(s)")

        return_item_count = ReturnTaskItem.objects.filter(product=product).count()
        if return_item_count > 0:
            reasons.append(f"{return_item_count} return task record(s)")

        cust_return_count = CustomerReturnExchange.objects.filter(order_item__product=product).count()
        if cust_return_count > 0:
            reasons.append(f"{cust_return_count} customer return/exchange record(s)")

        cart_count = CartItem.objects.filter(product=product).count()
        if cart_count > 0:
            reasons.append(f"{cart_count} customer active cart item(s)")

        collection_count = product.collections.count()
        if collection_count > 0:
            reasons.append(f"{collection_count} featured collection(s)")

        variant_count = product.variants.count()
        if variant_count > 0:
            reasons.append(f"{variant_count} child pack size variant(s)")

        # 3. If any operational linkage exists -> BLOCK DELETION
        if reasons:
            reasons_summary = ", ".join(reasons)
            return Response(
                {
                    "error": (
                        f"Cannot delete '{product.name}' because it is linked to active operational data: {reasons_summary}. "
                        "Products with existing inventory, orders, or store pricing cannot be deleted to protect stock and financial records. "
                        "Please deactivate this product instead by editing it and turning off 'Status'."
                    ),
                    "reasons": reasons
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        # 4. Product is strictly a standalone/unused master catalog entry -> SAFE TO DELETE
        product_name = product.name
        
        # Clean up primary photo from storage if present (works for both local disk and S3)
        try:
            if product.image_primary:
                product.image_primary.delete(save=False)
        except Exception:
            pass

        product.delete()
        return Response(
            {"message": f"Product '{product_name}' was successfully deleted from Master Catalog."},
            status=status.HTTP_200_OK
        )

    @action(detail=True, methods=['post'], url_path='upload-gallery-image')
    def upload_gallery_image(self, request, pk=None):
        """Uploads an additional image to product gallery."""
        product = self.get_object()
        file = request.FILES.get('image')
        if not file:
            return Response({'error': 'No image file provided in "image" field.'}, status=status.HTTP_400_BAD_REQUEST)
        
        crop_anchor = request.data.get('crop_anchor', 'center') or 'center'
        from catalog.models import ProductGalleryImage
        existing_count = product.gallery_images.count()
        gallery_img = ProductGalleryImage(
            product=product,
            image=file,
            display_order=existing_count + 1
        )
        gallery_img._crop_anchor = crop_anchor
        gallery_img.save()
        
        serializer = self.get_serializer(product)
        return Response({
            'status': 'success',
            'image_id': gallery_img.id,
            'image_url': request.build_absolute_uri(gallery_img.image.url) if gallery_img.image else None,
            'display_order': gallery_img.display_order,
            'product': serializer.data
        }, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post', 'delete'], url_path='delete-gallery-image')
    def delete_gallery_image(self, request, pk=None):
        """Deletes an additional image from product gallery."""
        product = self.get_object()
        image_id = request.data.get('image_id') or request.query_params.get('image_id')
        if not image_id:
            return Response({'error': 'Image ID required.'}, status=status.HTTP_400_BAD_REQUEST)
        
        from catalog.models import ProductGalleryImage
        gallery_img = product.gallery_images.filter(id=image_id).first()
        if not gallery_img:
            return Response({'error': 'Gallery image not found for this product.'}, status=status.HTTP_404_NOT_FOUND)
        
        try:
            if gallery_img.image:
                gallery_img.image.delete(save=False)
        except Exception:
            pass
        gallery_img.delete()
        serializer = self.get_serializer(product)
        return Response({
            'status': 'success', 
            'message': 'Gallery image removed.',
            'product': serializer.data
        })

    @action(detail=True, methods=['post'], url_path='set-primary-image')
    def set_primary_image(self, request, pk=None):
        """Sets a gallery image as the primary cover image and moves current primary to gallery."""
        product = self.get_object()
        image_id = request.data.get('image_id')
        if not image_id:
            return Response({'error': 'Image ID required.'}, status=status.HTTP_400_BAD_REQUEST)
        
        from catalog.models import ProductGalleryImage
        gallery_img = product.gallery_images.filter(id=image_id).first()
        if not gallery_img:
            return Response({'error': 'Gallery image not found for this product.'}, status=status.HTTP_404_NOT_FOUND)
        
        old_primary = product.image_primary
        new_primary = gallery_img.image
        
        product.image_primary = new_primary
        product.save(update_fields=['image_primary'])
        
        if old_primary:
            gallery_img.image = old_primary
            gallery_img.save(update_fields=['image'])
        else:
            gallery_img.delete()
            
        serializer = self.get_serializer(product)
        return Response({'status': 'success', 'product': serializer.data})

    @action(detail=True, methods=['post', 'delete'], url_path='delete-primary-image')
    def delete_primary_image(self, request, pk=None):
        """Deletes primary image. If gallery images exist, promotes the first one to primary."""
        product = self.get_object()
        if product.image_primary:
            try:
                product.image_primary.delete(save=False)
            except Exception:
                pass
            
        first_gallery = product.gallery_images.first()
        if first_gallery:
            product.image_primary = first_gallery.image
            product.save(update_fields=['image_primary'])
            first_gallery.delete()
        else:
            product.image_primary = None
            product.save(update_fields=['image_primary'])
            
        serializer = self.get_serializer(product)
        return Response({'status': 'success', 'product': serializer.data})

    @action(detail=True, methods=['post'], url_path='enrich-gs1')
    def enrich_from_gs1(self, request, pk=None):
        """Fetches GS1 / FMCG registry metadata and links/enriches existing SKU safely."""
        product = self.get_object()
        from catalog.gs1_service import safe_enrich_or_create_product
        try:
            updated_prod, _, outcome = safe_enrich_or_create_product(
                product.barcode,
                category_id=product.category_id,
                created_by=request.user,
            )
        except (ValueError, Exception) as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        serializer = self.get_serializer(updated_prod)
        return Response({
            'status': 'success',
            'outcome': outcome,
            'message': f"Product '{updated_prod.name}' linked with FMCG Master specifications.",
            'product': serializer.data
        })

    @action(detail=False, methods=['get'], url_path='gs1-lookup')
    def gs1_lookup(self, request):
        """Lookup product details by GTIN/barcode/SKU from local FMCG Master / configured GS1 provider."""
        barcode = (
            request.query_params.get('barcode', '').strip()
            or request.query_params.get('gtin', '').strip()
            or request.query_params.get('sku', '').strip()
        )
        if not barcode:
            return Response({'error': 'GTIN, Barcode, or SKU parameter is required.'}, status=status.HTTP_400_BAD_REQUEST)

        from catalog.gs1_service import extract_sku_defaults_from_fmcg, lookup_gs1_product_data
        try:
            data = lookup_gs1_product_data(barcode)
        except Exception as exc:
            return Response({'found': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if not data or not data.get('found'):
            return Response({'found': False, 'message': data.get('error') or 'No GS1 record found for this barcode.'}, status=status.HTTP_404_NOT_FOUND)

        local_master = GS1MasterProduct.objects.prefetch_related('sections').filter(gtin=barcode).first()
        sku_prefill = extract_sku_defaults_from_fmcg(local_master) if local_master else None
        existing = Product.objects.filter(
            Q(barcode=barcode) | Q(sku=barcode) | Q(gs1_record__gtin=barcode, parent_product__isnull=True)
        ).first()
        return Response({
            'found': True,
            'data': data,
            'source': data.get('source'),
            'fmcg_product_id': local_master.id if local_master else data.get('fmcg_product_id'),
            'sku_prefill': sku_prefill,
            'already_in_catalog': existing is not None,
            'catalog_product_id': existing.id if existing else None,
            'existing_sku_name': existing.name if existing else None,
            'existing_sku_code': (existing.sku or existing.barcode) if existing else None,
        })

    @action(detail=False, methods=['post'], url_path='gs1-onboard')
    def gs1_onboard(self, request):
        """Register a retail DRAFT SKU from GS1 Master requiring manual existing Store Category selection."""
        barcode = request.data.get('barcode', '').strip()
        if not barcode:
            return Response({'error': 'Barcode parameter is required.'}, status=status.HTTP_400_BAD_REQUEST)

        category_id = request.data.get('category_id')
        sid, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id') or request.data.get('store'), allow_global_for_admin=True)
        if err:
            return err
        selling_price = request.data.get('selling_price')
        purchase_price = request.data.get('purchase_price')
        search_keywords = request.data.get('search_keywords') or ''
        custom_name = request.data.get('custom_name')

        from warehouse.models import Store
        from catalog.gs1_service import onboard_product_from_gs1
        store_obj = Store.objects.filter(id=sid).first() if sid else None
        try:
            product = onboard_product_from_gs1(
                barcode=barcode,
                category_id=category_id,
                store=store_obj,
                selling_price=selling_price,
                purchase_price=purchase_price,
                search_keywords=search_keywords,
                name=custom_name,
                created_by=request.user,
            )
        except (ValueError, Exception) as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        store_prod = StoreProduct.objects.filter(product=product, store=store_obj).first() if store_obj else None
        serializer = self.get_serializer(product)
        return Response({
            'status': 'success',
            'message': f"Draft SKU '{product.name}' created and linked to FMCG Master.",
            'product': serializer.data,
            'store_price': store_prod.price if store_prod else None,
            'discount': store_prod.discount if store_prod else None
        }, status=status.HTTP_201_CREATED)

    # 6-State SKU Verification & Publishing Lifecycle Actions

    @action(detail=True, methods=['post'], url_path='submit-verification', permission_classes=[IsCentralCatalogManagerOrReadOnly])
    def submit_verification(self, request, pk=None):
        """Submit a DRAFT or REJECTED SKU for Admin/CEO verification."""
        product = self.get_object()
        if product.sku_status not in ('DRAFT', 'REJECTED'):
            return Response(
                {'error': f"Cannot submit SKU from status '{product.sku_status}'. Only DRAFT or REJECTED SKUs can be submitted."},
                status=status.HTTP_400_BAD_REQUEST
            )
        if not product.category_id:
            return Response({'error': 'Internal Store Category is required before submitting for verification.'}, status=status.HTTP_400_BAD_REQUEST)
        if not product.name:
            return Response({'error': 'Product name is required.'}, status=status.HTTP_400_BAD_REQUEST)

        prev_status = product.sku_status
        product.sku_status = 'PENDING_VERIFICATION'
        product.is_active = False
        product.submitted_by = request.user
        product.submitted_at = timezone.now()
        product.rejection_reason = ''
        product.save(update_fields=['sku_status', 'is_active', 'submitted_by', 'submitted_at', 'rejection_reason'])
        StoreProduct.objects.filter(product=product, is_active=True).update(is_active=False)

        SKUAuditLog.objects.create(
            product=product,
            action='SUBMITTED_FOR_VERIFICATION',
            from_status=prev_status,
            to_status='PENDING_VERIFICATION',
            performed_by=request.user,
            notes=str(request.data.get('notes', '')).strip(),
        )
        return Response({'status': 'success', 'product': self.get_serializer(product).data})

    @action(detail=True, methods=['post'], url_path='verify', permission_classes=[IsSuperAdminOrAdmin])
    def verify_sku(self, request, pk=None):
        """Approve (`approve=True` -> VERIFIED) or reject (`approve=False` -> REJECTED). Exclusive to ADMIN/CEO."""
        product = self.get_object()
        approve_raw = request.data.get('approve', True)
        approve = str(approve_raw).lower() not in ('false', '0', 'no')
        notes = str(request.data.get('notes', '') or request.data.get('reason', '')).strip()
        prev_status = product.sku_status

        if not approve:
            reason = str(request.data.get('reason') or notes or '').strip()
            if not reason:
                return Response({'error': 'A rejection reason is required when rejecting a SKU.'}, status=status.HTTP_400_BAD_REQUEST)
            product.sku_status = 'REJECTED'
            product.is_active = False
            product.verified_by = request.user
            product.verified_at = timezone.now()
            product.rejection_reason = reason
            product.save(update_fields=['sku_status', 'is_active', 'verified_by', 'verified_at', 'rejection_reason'])
            StoreProduct.objects.filter(product=product, is_active=True).update(is_active=False)
            SKUAuditLog.objects.create(
                product=product,
                action='REJECTED',
                from_status=prev_status,
                to_status='REJECTED',
                performed_by=request.user,
                notes=reason,
            )
            return Response({'status': 'success', 'product': self.get_serializer(product).data})

        if product.sku_status not in ('PENDING_VERIFICATION', 'DRAFT', 'REJECTED', 'POS_ONLY'):
            return Response(
                {'error': f"Cannot verify SKU from status '{product.sku_status}'."},
                status=status.HTTP_400_BAD_REQUEST
            )
        if not product.category_id:
            return Response({'error': 'Internal Store Category must be selected before verification.'}, status=status.HTTP_400_BAD_REQUEST)

        product.sku_status = 'VERIFIED'
        product.is_active = False
        product.verified_by = request.user
        product.verified_at = timezone.now()
        product.rejection_reason = ''
        product.save(update_fields=['sku_status', 'is_active', 'verified_by', 'verified_at', 'rejection_reason'])

        SKUAuditLog.objects.create(
            product=product,
            action='VERIFIED',
            from_status=prev_status,
            to_status='VERIFIED',
            performed_by=request.user,
            notes=notes or 'Verified by Admin/CEO',
        )
        return Response({'status': 'success', 'product': self.get_serializer(product).data})

    @action(detail=True, methods=['post'], url_path='reject', permission_classes=[IsSuperAdminOrAdmin])
    def reject_sku(self, request, pk=None):
        """Reject a SKU with mandatory reason. Exclusive to ADMIN/CEO."""
        mut = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        mut['approve'] = False
        request._full_data = mut
        return self.verify_sku(request, pk=pk)

    @action(detail=True, methods=['post'], url_path='publish', permission_classes=[IsSuperAdminOrAdmin])
    def publish_sku(self, request, pk=None):
        """Publish a VERIFIED SKU to LIVE customer-facing state. Exclusive to ADMIN/CEO."""
        product = self.get_object()
        if product.sku_status not in ('VERIFIED', 'LIVE'):
            return Response(
                {'error': f"SKU must be VERIFIED before publishing to LIVE (current status: '{product.sku_status}')."},
                status=status.HTTP_400_BAD_REQUEST
            )
        if not product.category_id:
            return Response({'error': 'Internal Store Category is required before publishing.'}, status=status.HTTP_400_BAD_REQUEST)
        has_price = (product.mrp is not None and product.mrp > 0) or StoreProduct.objects.filter(product=product, price__gt=0).exists()
        if not has_price:
            return Response({'error': 'A positive MRP or Store Selling Price is required before publishing LIVE.'}, status=status.HTTP_400_BAD_REQUEST)

        prev_status = product.sku_status
        product.sku_status = 'LIVE'
        product.is_active = True
        product.published_by = request.user
        product.published_at = timezone.now()
        product.archived_at = None
        product.save(update_fields=['sku_status', 'is_active', 'published_by', 'published_at', 'archived_at'])
        StoreProduct.objects.filter(product=product).update(is_active=True)

        SKUAuditLog.objects.create(
            product=product,
            action='PUBLISHED',
            from_status=prev_status,
            to_status='LIVE',
            performed_by=request.user,
            notes=str(request.data.get('notes', 'Published to LIVE customer storefront')).strip(),
        )
        return Response({'status': 'success', 'product': self.get_serializer(product).data})

    @action(detail=True, methods=['post'], url_path='archive', permission_classes=[IsSuperAdminOrAdmin])
    def archive_sku(self, request, pk=None):
        """Archive a SKU and remove it from customer storefront. Exclusive to ADMIN/CEO."""
        product = self.get_object()
        prev_status = product.sku_status
        product.sku_status = 'ARCHIVED'
        product.is_active = False
        product.archived_at = timezone.now()
        product.save(update_fields=['sku_status', 'is_active', 'archived_at'])
        StoreProduct.objects.filter(product=product, is_active=True).update(is_active=False)

        SKUAuditLog.objects.create(
            product=product,
            action='ARCHIVED',
            from_status=prev_status,
            to_status='ARCHIVED',
            performed_by=request.user,
            notes=str(request.data.get('notes', 'Archived SKU')).strip(),
        )
        return Response({'status': 'success', 'product': self.get_serializer(product).data})

    @action(detail=True, methods=['post'], url_path='reopen-draft', permission_classes=[IsCentralCatalogManagerOrReadOnly])
    def reopen_draft(self, request, pk=None):
        """Move a REJECTED or ARCHIVED SKU back into DRAFT for re-editing."""
        product = self.get_object()
        if product.sku_status not in ('REJECTED', 'ARCHIVED', 'PENDING_VERIFICATION'):
            return Response({'error': f"Cannot move '{product.sku_status}' back to DRAFT directly."}, status=status.HTTP_400_BAD_REQUEST)
        prev_status = product.sku_status
        product.sku_status = 'DRAFT'
        product.is_active = False
        product.save(update_fields=['sku_status', 'is_active'])
        StoreProduct.objects.filter(product=product, is_active=True).update(is_active=False)

        SKUAuditLog.objects.create(
            product=product,
            action='REOPENED_AS_DRAFT',
            from_status=prev_status,
            to_status='DRAFT',
            performed_by=request.user,
            notes=str(request.data.get('notes', '')).strip(),
        )
        return Response({'status': 'success', 'product': self.get_serializer(product).data})

    @action(detail=True, methods=['get'], url_path='audit-logs', permission_classes=[IsStaffOrAdmin])
    def audit_logs(self, request, pk=None):
        product = self.get_object()
        logs = product.audit_logs.select_related('performed_by').all()[:100]
        return Response(AdminSKUAuditLogSerializer(logs, many=True).data)

    @action(detail=False, methods=['post'], url_path='loose-create')
    def loose_create(self, request):
        """Create a loose commodity item with auto-generated 13-digit GS1 In-Store EAN barcode in DRAFT."""
        name = request.data.get('name', '').strip()
        if not name:
            return Response({'error': 'Name is required for loose product.'}, status=status.HTTP_400_BAD_REQUEST)

        category_id = request.data.get('category_id')
        unit = request.data.get('unit', 'kg')
        net_quantity = request.data.get('net_quantity', 1.0)
        mrp = request.data.get('mrp', 0.0)
        sid, err = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id') or request.data.get('store'), allow_global_for_admin=True)
        if err:
            return err
        selling_price = request.data.get('selling_price')
        search_keywords = request.data.get('search_keywords', '')
        parent_product_id = request.data.get('parent_product_id')

        from warehouse.models import Store
        from catalog.gs1_service import onboard_loose_product
        store_obj = Store.objects.filter(id=sid).first() if sid else None
        try:
            product = onboard_loose_product(
                name=name,
                category_id=category_id,
                unit=unit,
                net_quantity=net_quantity,
                mrp=mrp,
                store=store_obj,
                selling_price=selling_price,
                search_keywords=search_keywords,
                parent_product_id=parent_product_id,
                created_by=request.user,
            )
        except (ValueError, Exception) as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        store_prod = StoreProduct.objects.filter(product=product, store=store_obj).first() if store_obj else None

        serializer = self.get_serializer(product)
        return Response({
            'status': 'success',
            'message': f"Loose item '{product.name}' created with barcode {product.barcode}",
            'product': serializer.data,
            'store_price': store_prod.price if store_prod else None,
            'discount': store_prod.discount if store_prod else None
        }, status=status.HTTP_201_CREATED)
