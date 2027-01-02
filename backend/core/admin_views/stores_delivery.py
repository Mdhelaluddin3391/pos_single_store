from decimal import Decimal

from django.db import transaction
from django.db.models import Sum, Q
from django.utils import timezone
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response

from orders.models import OrderPayment
from warehouse.models import Store, Bin, Zone, Rack, Shelf, DeliveryZone
from delivery.models import RiderProfile, Delivery
from core.accounting_services import record_shift_cash_movement
from core.admin_serializers import (
    AdminDeliverySerializer,
    AdminDeliveryZoneSerializer,
    AdminRiderSerializer,
    AdminStoreSerializer,
)
from core.permissions import IsStaffOrAdmin, IsManagerOrAdmin, IsEmployeeOrManager, IsSupervisorOrManagerOrAdmin
from core.utils.stores import (
    resolve_authorized_store_id,
    user_can_access_store,
    get_user_allowed_store_ids,
    is_global_admin,
    save_store_for_user,
)


class AdminStoreViewSet(viewsets.ModelViewSet):
    permission_classes = [IsManagerOrAdmin]
    serializer_class = AdminStoreSerializer

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsStaffOrAdmin()]
        return [IsManagerOrAdmin()]

    def get_queryset(self):
        from django.db.models import Count, Q
        qs = Store.objects.all().select_related('online_config', 'pos_config', 'tenant', 'parent_hub').annotate(
            _staff_count=Count('employees', filter=Q(employees__is_active=True), distinct=True),
            _bins_count=Count('zones__racks__shelves__bins', distinct=True),
            _staging_bins_count=Count('staging_bins', distinct=True),
            _child_stores_count=Count('child_stores', distinct=True),
        ).order_by('id')
        allowed = get_user_allowed_store_ids(self.request.user)
        if allowed is not None:
            if not allowed:
                return Store.objects.none()
            qs = qs.filter(id__in=allowed)
        return qs

    def create(self, request, *args, **kwargs):
        user_role = getattr(request.user, 'role', '')
        if user_role not in ['ADMIN', 'CEO'] and not getattr(request.user, 'is_superuser', False):
            return Response(
                {"error": "Permission Denied: Only Admins and CEOs can register new Store facilities."},
                status=status.HTTP_403_FORBIDDEN
            )
        from core.utils.stores import resolve_user_tenant_id
        from saas.entitlements import check_can_create_store
        tid = resolve_user_tenant_id(request.user)
        if not tid and is_global_admin(request.user):
            from warehouse.models import Tenant
            req_tid = request.data.get('tenant') or request.data.get('tenant_id')
            if req_tid and str(req_tid).isdigit():
                tid = int(req_tid)
            else:
                default_t = Tenant.objects.filter(slug='default').first() or Tenant.objects.first()
                tid = default_t.id if default_t else None
        target_type = request.data.get('store_type') or 'DARK_STORE'
        allowed, err_msg = check_can_create_store(tid, target_type)
        if not allowed:
            return Response(
                {"error": err_msg, "code": "PLAN_LIMIT_REACHED"},
                status=status.HTTP_403_FORBIDDEN
            )
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        from django.utils import timezone
        from core.utils.audit import record_audit_log
        save_store_for_user(serializer, self.request.user)
        store = serializer.instance
        if store:
            record_audit_log(
                action='STORE_CREATE',
                summary=f'Created {store.store_type} store: {store.name}',
                request=self.request,
                store=store,
                target_model='Store',
                target_id=str(store.id),
                changes={'store_type': store.store_type, 'bin_tracking_enabled': store.bin_tracking_enabled},
            )
            if self.request.user and self.request.user.is_authenticated:
                self.request.user.registered_stores.add(store)
            if store.tenant_id and not store.tenant.onboarding_completed:
                store.tenant.onboarding_completed = True
                store.tenant.onboarding_completed_at = timezone.now()
                store.tenant.save(update_fields=['onboarding_completed', 'onboarding_completed_at', 'updated_at'])

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        from saas.entitlements import check_can_create_store

        instance = self.get_object()
        user = self.request.user
        is_owner = getattr(user, 'role', '') in ('ADMIN', 'CEO') or getattr(user, 'is_superuser', False)
        new_type = serializer.validated_data.get('store_type', instance.store_type)
        norm_new_type = 'SUPER_STORE' if new_type == 'RETAIL_STORE' else new_type
        norm_old_type = 'SUPER_STORE' if instance.store_type == 'RETAIL_STORE' else instance.store_type
        new_active = serializer.validated_data.get('is_active', instance.is_active)

        type_changed = bool(norm_new_type != norm_old_type)
        reactivated = bool(not instance.is_active and new_active)

        if (type_changed or reactivated) and not is_owner:
            raise PermissionDenied('Only Admins and CEOs can change a store facility type or reactivate a store.')

        if (type_changed and new_active) or reactivated:
            allowed, err_msg = check_can_create_store(
                instance.tenant_id,
                norm_new_type,
                exclude_store_id=instance.id,
            )
            if not allowed:
                raise PermissionDenied({'error': err_msg, 'code': 'PLAN_LIMIT_REACHED'})

        save_store_for_user(serializer, self.request.user)
        store = serializer.instance
        if store:
            from core.utils.audit import record_audit_log
            changed_keys = list(serializer.validated_data.keys())
            record_audit_log(
                action='SETTINGS_UPDATE' if any(k in changed_keys for k in ('terminal_config', 'bill_template', 'bill_config', 'upi_id', 'whatsapp_api_enabled')) else 'STORE_UPDATE',
                summary=f'Updated store settings for {store.name}',
                request=self.request,
                store=store,
                target_model='Store',
                target_id=str(store.id),
                changes={'fields': [k for k in changed_keys if k != 'whatsapp_api_token']},
            )

    def destroy(self, request, *args, **kwargs):
        user_role = getattr(request.user, 'role', '')
        if user_role not in ['ADMIN', 'CEO'] and not getattr(request.user, 'is_superuser', False):
            return Response(
                {"error": "Permission Denied: Only Admins and CEOs are authorized to delete Stores."},
                status=status.HTTP_403_FORBIDDEN
            )
        store = self.get_object()
        from orders.models import Order
        from inventory.models import Inventory
        orders_count = Order.objects.filter(store=store).count()
        inv_count = Inventory.objects.filter(store=store).filter(
            Q(on_hand__gt=0) | Q(quarantined__gt=0)
        ).count()
        staff_count = store.employees.count()
        if orders_count or inv_count or staff_count:
            return Response(
                {
                    "error": (
                        f"Cannot delete '{store.name}' because it has {orders_count} order(s), "
                        f"{inv_count} active stock record(s), and {staff_count} assigned staff member(s). "
                        "Deactivate the store instead to preserve audit history."
                    ),
                    "orders_count": orders_count,
                    "inventory_count": inv_count,
                    "staff_count": staff_count,
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['post'], url_path='generate-bulk-locations')
    def generate_bulk_locations(self, request, pk=None):
        store = self.get_object()
        zone_name = request.data.get('zone_name')
        zone_code = request.data.get('zone_code')
        rack_number = request.data.get('rack_number')
        try:
            rack_int = int(rack_number)
            shelves_count = int(request.data.get('shelves', 1))
            bins_per_shelf = int(request.data.get('bins_per_shelf', 1))
        except (TypeError, ValueError):
            return Response({"error": "rack_number, shelves and bins_per_shelf must be valid integers"}, status=status.HTTP_400_BAD_REQUEST)

        if not all([zone_name, zone_code]) or rack_int < 1 or not (1 <= shelves_count <= 26) or not (1 <= bins_per_shelf <= 100):
            return Response({"error": "Invalid zone, rack, shelf (1-26), or bin (1-100) values."}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            zone, _ = Zone.objects.get_or_create(store=store, code=str(zone_code).upper().strip(), defaults={'name': str(zone_name).strip()})
            rack, _ = Rack.objects.get_or_create(zone=zone, rack_number=rack_int)
            shelf_codes = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
            for i in range(shelves_count):
                shelf_code = shelf_codes[i]
                shelf, _ = Shelf.objects.get_or_create(rack=rack, shelf_code=shelf_code, defaults={'level': i + 1})
                for j in range(1, bins_per_shelf + 1):
                    Bin.objects.get_or_create(shelf=shelf, bin_number=j)

        return Response({"status": "Bulk locations generated successfully"})

    @action(detail=True, methods=['post'], url_path='test-whatsapp')
    def test_whatsapp(self, request, pk=None):
        """Send a test WhatsApp message using this store's configured API credentials."""
        store = self.get_object()
        phone = str(request.data.get('phone') or '').strip()
        if not phone:
            return Response({'error': 'Enter a mobile number to send the test message.'}, status=status.HTTP_400_BAD_REQUEST)
        from core.whatsapp_service import send_whatsapp_message
        store_name = store.pos_display_name or store.name
        msg = (
            f"Test message from {store_name}.\n"
            f"Your WhatsApp Business API integration is connected and ready for automated bills and Pay Later reminders."
        )
        result = send_whatsapp_message(store=store, phone=phone, text_message=msg)
        if not result['sent']:
            return Response({'success': False, 'error': result['error'], 'status': result['status']}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            'success': True,
            'message': 'Test WhatsApp message sent successfully!',
            'provider_message_id': result.get('provider_message_id'),
        })

    @action(detail=True, methods=['get'], url_path='demo-status')
    def demo_status(self, request, pk=None):
        """Returns whether practice/demo records exist for this store."""
        store = self.get_object()
        from orders.models import Order
        from pos.models import PosItem
        demo_items = PosItem.objects.filter(store=store, barcode__startswith='DEMO-').count()
        demo_orders = Order.objects.filter(store=store, client_bill_id__startswith=f'DEMO-BILL-{store.id}-').count()
        return Response({
            'has_demo_data': bool(demo_items or demo_orders),
            'demo_items_count': demo_items,
            'demo_orders_count': demo_orders,
        })

    @action(detail=True, methods=['post'], url_path='load-demo-data')
    def load_demo_data(self, request, pk=None):
        """Safely seeds 5 clearly tagged DEMO items + 1 practice bill for onboarding."""
        store = self.get_object()
        if store.store_type == 'MEGA_STORE':
            return Response(
                {'error': 'Demo billing data is intended for Super Store (POS) or Dark Store (Online) branches.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        from orders.models import Order, OrderItem, OrderPayment
        from pos.models import PosItem

        sample_items = [
            ('DEMO-0001', '[DEMO] Classic Tea Pack 250g', Decimal('120.00'), Decimal('140.00'), Decimal('98.00'), 'pcs', False, Decimal('5.00')),
            ('DEMO-0002', '[DEMO] Basmati Rice Loose (1kg)', Decimal('95.00'), Decimal('110.00'), Decimal('78.00'), 'kg', True, Decimal('0.00')),
            ('DEMO-0003', '[DEMO] Biscuits Family Pack 300g', Decimal('35.00'), Decimal('40.00'), Decimal('28.00'), 'pcs', False, Decimal('18.00')),
            ('DEMO-0004', '[DEMO] Cooking Oil Pouch 1L', Decimal('145.00'), Decimal('165.00'), Decimal('128.00'), 'L', False, Decimal('5.00')),
            ('DEMO-0005', '[DEMO] Bath Soap Bar 100g', Decimal('38.00'), Decimal('45.00'), Decimal('30.00'), 'pcs', False, Decimal('18.00')),
        ]
        created_items = []
        created_count = 0
        with transaction.atomic():
            for bc, name, sp, mrp, cost, unit, is_loose, gst in sample_items:
                obj, created = PosItem.objects.get_or_create(
                    store=store,
                    barcode=bc,
                    defaults={
                        'name': name,
                        'selling_price': sp,
                        'mrp': mrp,
                        'purchase_cost': cost,
                        'stock_quantity': Decimal('25.000'),
                        'unit': unit,
                        'is_loose_item': is_loose,
                        'gst_rate': gst,
                        'search_keywords': 'demo practice sample',
                        'is_active': True,
                        'created_by': request.user,
                    },
                )
                created_items.append(obj)
                if created:
                    created_count += 1

            demo_cid = f'DEMO-BILL-{store.id}-001'
            demo_order_created = False
            if not Order.objects.filter(tenant_id=store.tenant_id, client_bill_id=demo_cid).exists():
                import uuid
                ch = 'ONLINE' if store.store_type == 'DARK_STORE' else 'OFFLINE'
                inv_no = store.generate_next_invoice_number(channel=ch)
                first_item = created_items[0]
                order = Order.objects.create(
                    tenant=store.tenant,
                    store=store,
                    cashier=request.user,
                    order_type=ch,
                    status='DELIVERED',
                    order_id=f"ED-DMO-{uuid.uuid4().hex[:5].upper()}",
                    invoice_number=inv_no,
                    client_bill_id=demo_cid,
                    customer_name='Demo Practice Customer',
                    payment_method='CASH',
                    total_amount=first_item.selling_price,
                    address_text=f'Practice Demo Bill — {store.name}',
                    delivered_at=timezone.now(),
                )
                OrderItem.objects.create(
                    order=order,
                    pos_item=first_item,
                    product_name=first_item.name,
                    price=first_item.selling_price,
                    cost_price=first_item.purchase_cost,
                    quantity=1,
                    picked_quantity=1,
                )
                OrderPayment.objects.create(
                    order=order,
                    payment_method='CASH',
                    amount=first_item.selling_price,
                )
                demo_order_created = True

        return Response({
            'success': True,
            'message': f'Loaded {created_count} demo item(s)' + (' and 1 practice bill.' if demo_order_created else ' (demo bill already present).'),
            'demo_items_created': created_count,
            'demo_order_created': demo_order_created,
        })

    @action(detail=True, methods=['post'], url_path='clear-demo-data')
    def clear_demo_data(self, request, pk=None):
        """Safely removes ONLY tagged DEMO- items and DEMO-BILL- practice orders."""
        store = self.get_object()
        from orders.models import Order
        from pos.models import PosItem
        with transaction.atomic():
            del_orders, _ = Order.objects.filter(store=store, client_bill_id__startswith=f'DEMO-BILL-{store.id}-').delete()
            del_items, _ = PosItem.objects.filter(store=store, barcode__startswith='DEMO-').delete()
        return Response({
            'success': True,
            'message': f'Cleared demo data ({del_items} item record(s), {del_orders} order record(s)).',
        })

    @action(detail=True, methods=['post', 'delete'], url_path='logo')
    def manage_logo(self, request, pk=None):
        """Upload or remove the store's receipt/brand logo image (PNG/JPG/WebP, max 2MB)."""
        store = self.get_object()
        if request.method == 'DELETE':
            if store.logo:
                store.logo.delete(save=False)
                store.logo = None
                store.save(update_fields=['logo'])
            return Response({'success': True, 'logo': None})

        uploaded = request.FILES.get('logo')
        if not uploaded:
            return Response({'error': 'Please choose an image file to upload.'}, status=status.HTTP_400_BAD_REQUEST)
        if getattr(uploaded, 'size', 0) > 2 * 1024 * 1024:
            return Response({'error': 'Logo image must be 2 MB or smaller.'}, status=status.HTTP_400_BAD_REQUEST)

        # Decode & re-encode via Pillow to strip EXIF and prevent HTML/SVG polyglot XSS
        import io
        import uuid
        from PIL import Image
        from django.core.files.base import ContentFile

        try:
            Image.MAX_IMAGE_PIXELS = 25_000_000
            raw_bytes = uploaded.read()
            img = Image.open(io.BytesIO(raw_bytes))
            if (img.format or '').upper() not in {'PNG', 'JPEG', 'JPG', 'WEBP'}:
                return Response({'error': 'Only valid PNG, JPG, or WebP logo images are allowed.'}, status=status.HTTP_400_BAD_REQUEST)
            img = img.convert('RGBA') if img.mode in ('RGBA', 'LA', 'P') else img.convert('RGB')
            img.thumbnail((512, 512))
            buf = io.BytesIO()
            img.save(buf, format='PNG', optimize=True)
            safe_name = f"t{store.tenant_id or 0}_s{store.id}_{uuid.uuid4().hex[:8]}.png"
            safe_file = ContentFile(buf.getvalue(), name=safe_name)
        except Exception:
            return Response({'error': 'Invalid or corrupted image file.'}, status=status.HTTP_400_BAD_REQUEST)

        if store.logo:
            store.logo.delete(save=False)
        store.logo.save(safe_name, safe_file, save=True)
        try:
            logo_url = request.build_absolute_uri(store.logo.url)
        except Exception:
            logo_url = store.logo.url
        return Response({'success': True, 'logo': logo_url})

    @action(detail=True, methods=['get', 'post'], url_path='delivery-zones')
    def manage_delivery_zones(self, request, pk=None):
        store = self.get_object()
        if request.method == 'GET':
            zones = store.delivery_zones.all().order_by('id')
            serializer = AdminDeliveryZoneSerializer(zones, many=True)
            return Response(serializer.data)

        if store.store_type != 'DARK_STORE':
            return Response(
                {'error': 'Geofence delivery zones are supported only on Online Dark Stores.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # POST: Bulk sync or save zones
        data = request.data
        zones_data = data.get('zones')
        if zones_data is None and isinstance(data, list):
            zones_data = data
        elif zones_data is None and isinstance(data, dict):
            # Single zone create
            serializer = AdminDeliveryZoneSerializer(data={**data, 'store': store.id})
            if serializer.is_valid():
                serializer.save()
                return Response(serializer.data, status=status.HTTP_201_CREATED)
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        # Full sync of zones list
        with transaction.atomic():
            incoming_ids = []
            saved_zones = []
            for z_data in (zones_data or []):
                z_id = z_data.get('id')
                name = z_data.get('name') or f"Zone {len(incoming_ids) + 1}"
                zone_type = z_data.get('zone_type', 'POLYGON')
                coordinates = z_data.get('coordinates', [])
                color = z_data.get('color', '#10B981')
                delivery_fee = z_data.get('delivery_fee')
                min_order_amount = z_data.get('min_order_amount')
                estimated_delivery_time = z_data.get('estimated_delivery_time')
                is_active = z_data.get('is_active', True)

                # Sanitize empty strings
                delivery_fee_val = None if (delivery_fee is None or delivery_fee == '') else delivery_fee
                min_order_val = None if (min_order_amount is None or min_order_amount == '') else min_order_amount
                est_time_val = None if (not estimated_delivery_time) else str(estimated_delivery_time).strip()

                if z_id and str(z_id).isdigit():
                    try:
                        zone = DeliveryZone.objects.get(id=int(z_id), store=store)
                        zone.name = name
                        zone.zone_type = zone_type
                        zone.coordinates = coordinates
                        zone.color = color
                        zone.delivery_fee = delivery_fee_val
                        zone.min_order_amount = min_order_val
                        zone.estimated_delivery_time = est_time_val
                        zone.is_active = is_active
                        zone.save()
                        incoming_ids.append(zone.id)
                        saved_zones.append(zone)
                        continue
                    except (DeliveryZone.DoesNotExist, ValueError, TypeError):
                        pass

                # Create new
                zone = DeliveryZone.objects.create(
                    store=store,
                    name=name,
                    zone_type=zone_type,
                    coordinates=coordinates,
                    color=color,
                    delivery_fee=delivery_fee_val,
                    min_order_amount=min_order_val,
                    estimated_delivery_time=est_time_val,
                    is_active=is_active
                )
                incoming_ids.append(zone.id)
                saved_zones.append(zone)

            # If replace_all is True or default sync behavior, remove zones not in list
            if data.get('replace_all', True):
                store.delivery_zones.exclude(id__in=incoming_ids).delete()

        serializer = AdminDeliveryZoneSerializer(saved_zones, many=True)
        return Response({
            'status': 'success',
            'count': len(saved_zones),
            'zones': serializer.data
        })

    @action(detail=True, methods=['post'], url_path='test-serviceability')
    def test_serviceability(self, request, pk=None):
        store = self.get_object()
        lat = request.data.get('lat')
        lng = request.data.get('lng')
        if lat is None or lng is None:
            return Response({'error': 'lat and lng are required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            lat, lng = float(lat), float(lng)
        except (ValueError, TypeError):
            return Response({'error': 'Invalid lat or lng numbers'}, status=status.HTTP_400_BAD_REQUEST)

        if store.store_type != 'DARK_STORE':
            return Response({'error': 'Serviceability check is only supported on Online Dark Stores.'}, status=status.HTTP_400_BAD_REQUEST)
        if store.latitude is None or store.longitude is None:
            return Response({'error': 'Dark Store coordinates (latitude/longitude) are not configured.'}, status=status.HTTP_400_BAD_REQUEST)

        from core.utils.geofence import haversine, is_point_in_zone
        dist = haversine(lat, lng, store.latitude, store.longitude)
        if dist == float('inf'):
            return Response({'error': 'Invalid coordinates for distance calculation.'}, status=status.HTTP_400_BAD_REQUEST)
        
        active_zones = list(store.delivery_zones.filter(is_active=True))
        matched_zone = None
        if active_zones:
            for z in active_zones:
                if is_point_in_zone(lat, lng, z):
                    matched_zone = z
                    break
            is_serviceable = matched_zone is not None
        else:
            allowed_radius = float(store.delivery_radius_km) if store.delivery_radius_km is not None else 5.0
            is_serviceable = (dist <= allowed_radius)

        fee = None
        if matched_zone and matched_zone.delivery_fee is not None:
            fee = float(matched_zone.delivery_fee)
        elif matched_zone:
            fee = 15.0
        else:
            per_km = float(store.delivery_fee_per_km) if store.delivery_fee_per_km is not None else 3.0
            fee = round(dist * per_km, 2)

        return Response({
            'is_serviceable': is_serviceable,
            'distance_km': round(dist, 2),
            'matched_zone': AdminDeliveryZoneSerializer(matched_zone).data if matched_zone else None,
            'has_custom_zones': len(active_zones) > 0,
            'total_active_zones': len(active_zones),
            'calculated_fee': fee,
            'estimated_time': matched_zone.estimated_delivery_time if matched_zone else None
        })


class AdminDeliveryZoneViewSet(viewsets.ModelViewSet):
    permission_classes = [IsManagerOrAdmin]
    serializer_class = AdminDeliveryZoneSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = DeliveryZone.objects.all().select_related('store').order_by('id')
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(store_id=sid)
        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied, ValidationError
        sid, err = resolve_authorized_store_id(self.request)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first()
        if not store or store.store_type != 'DARK_STORE':
            raise ValidationError({'store': 'Geofence delivery zones are supported only on Online Dark Stores.'})
        serializer.save(store=store)

    def perform_update(self, serializer):
        from rest_framework.exceptions import ValidationError
        instance = self.get_object()
        target_store = serializer.validated_data.get('store', instance.store)
        if not target_store or target_store.store_type != 'DARK_STORE':
            raise ValidationError({'store': 'Geofence delivery zones are supported only on Online Dark Stores.'})
        serializer.save()


class AdminRiderViewSet(viewsets.ModelViewSet):
    permission_classes = [IsSupervisorOrManagerOrAdmin]
    serializer_class = AdminRiderSerializer

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsEmployeeOrManager()]
        return [IsSupervisorOrManagerOrAdmin()]

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = RiderProfile.objects.all().select_related('user').order_by('-last_updated')
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(
                Q(user__store_id=sid) |
                Q(deliveries__package__order__store_id=sid)
            ).distinct()
        return qs

    @action(detail=True, methods=['post'])
    def settle_cash(self, request, pk=None):
        rider = self.get_object()
        try:
            amount = Decimal(str(request.data.get('amount') or 0))
        except Exception:
            return Response({'error': 'Invalid settlement amount.'}, status=status.HTTP_400_BAD_REQUEST)
        if amount <= Decimal('0.00'):
            return Response({'error': 'Settlement amount must be greater than ₹0.'}, status=status.HTTP_400_BAD_REQUEST)

        today = timezone.localtime(timezone.now()).date()
        scoped_sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        with transaction.atomic():
            from users.wallet_service import get_order_already_wallet_refunded
            cod_qs = rider.deliveries.select_related('package__order', 'package__order__store').filter(
                status='DELIVERED',
                package__order__payment_method__in=['COD', 'MIXED'],
            )
            if scoped_sid:
                cod_qs = cod_qs.filter(package__order__store_id=scoped_sid)
            cod_deliveries = list(cod_qs.order_by('delivered_at', 'id'))
            remaining_to_apply = amount
            settled_total = Decimal('0.00')
            settled_by_store = {}
            tx_ref = f"RIDER_COD_SETTLE_{rider.id}_{int(timezone.now().timestamp())}"

            for d in cod_deliveries:
                order = d.package.order if d.package else None
                if not order:
                    continue
                already_settled = OrderPayment.objects.filter(
                    order=order, payment_method='CASH'
                ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
                wallet_used = Decimal(str(order.wallet_amount_used or 0))
                eff_wallet = max(Decimal('0.00'), wallet_used - get_order_already_wallet_refunded(order)) if wallet_used > Decimal('0.00') else Decimal('0.00')
                cod_bill = max(Decimal('0.00'), Decimal(str(order.total_amount or 0)) - eff_wallet)
                owed = max(Decimal('0.00'), cod_bill - already_settled)
                if owed <= Decimal('0.00') or remaining_to_apply <= Decimal('0.00'):
                    continue
                alloc = min(owed, remaining_to_apply)
                OrderPayment.objects.create(
                    order=order,
                    amount=alloc,
                    payment_method='CASH',
                    transaction_id=tx_ref,
                )
                remaining_to_apply -= alloc
                settled_total += alloc
                if order.store_id:
                    settled_by_store[order.store] = settled_by_store.get(order.store, Decimal('0.00')) + alloc

            if settled_total == Decimal('0.00'):
                return Response(
                    {'error': 'No unpaid delivered COD orders found for this rider to settle.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if remaining_to_apply > Decimal('0.00'):
                transaction.set_rollback(True)
                return Response(
                    {'error': f'Settlement amount ₹{amount} exceeds pending rider COD due (₹{settled_total}).'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            from core.accounting_services import record_shift_cash_movement
            if settled_by_store:
                for st_obj, st_amt in settled_by_store.items():
                    record_shift_cash_movement(
                        store=st_obj,
                        amount=st_amt,
                        tx_type='CASH_IN',
                        reason=f"Rider COD Settled: {rider.user.name or rider.user.phone}",
                        user=request.user,
                    )
            else:
                target_store = Store.objects.filter(id=scoped_sid).first() if scoped_sid else getattr(rider.user, 'store', None)
                record_shift_cash_movement(
                    store=target_store,
                    amount=settled_total,
                    tx_type='CASH_IN',
                    reason=f"Rider COD Settled: {rider.user.name or rider.user.phone}",
                    user=request.user,
                )

        refreshed = self.get_serializer(rider).data
        return Response({
            'message': f'COD Cash of ₹{amount} reconciled (recorded ₹{settled_total}) for rider {rider.user.name or rider.user.phone}.',
            'rider_id': rider.id,
            'settled_amount': float(settled_total),
            'remaining_cod_expected': refreshed.get('cod_expected_today', 0.0),
            'settled_at': timezone.now().isoformat(),
        })


class AdminDeliveryViewSet(viewsets.ModelViewSet):
    permission_classes = [IsSupervisorOrManagerOrAdmin]
    serializer_class = AdminDeliverySerializer

    def get_permissions(self):
        if self.request.method in SAFE_METHODS or self.action == 'assign_rider':
            return [IsEmployeeOrManager()]
        return [IsSupervisorOrManagerOrAdmin()]

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = Delivery.objects.filter(package__order__order_type='ONLINE', package__order__store__store_type='DARK_STORE').select_related('package__order__store', 'rider__user').order_by('-id')
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(package__order__store_id=sid)

        search = self.request.query_params.get('search') or self.request.query_params.get('q')
        if search:
            clean_s = str(search).strip().lstrip('#').strip()
            del_q = (
                Q(package__order__order_id__icontains=clean_s) |
                Q(package__order__invoice_number__icontains=clean_s) |
                Q(package__barcode__icontains=clean_s) |
                Q(rider__user__name__icontains=clean_s) |
                Q(rider__user__phone__icontains=clean_s)
            )
            if clean_s.isdigit():
                del_q |= Q(package__order__id=int(clean_s)) | Q(id=int(clean_s))
            qs = qs.filter(del_q)
        return qs

    @action(detail=True, methods=['post'])
    def assign_rider(self, request, pk=None):
        delivery = self.get_object()
        order = delivery.package.order if delivery.package else None
        if not order or order.order_type != 'ONLINE' or (order.store and order.store.store_type != 'DARK_STORE'):
            return Response({'error': 'Rider dispatch is supported only on Online Dark Store orders.'}, status=status.HTTP_400_BAD_REQUEST)
        order_store_id = order.store_id
        if order_store_id and not user_can_access_store(request.user, order_store_id):
            return Response({'error': 'Unauthorized for this delivery store.'}, status=status.HTTP_403_FORBIDDEN)
        rider_id = request.data.get('rider_id')
        if not rider_id:
            return Response({'error': 'rider_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            rider = RiderProfile.objects.select_related('user').get(id=rider_id)
            rider_store_id = getattr(rider.user, 'store_id', None)
            if order_store_id and rider_store_id and rider_store_id != order_store_id:
                return Response({'error': 'Selected rider belongs to a different store.'}, status=status.HTTP_400_BAD_REQUEST)
            delivery.rider = rider
            delivery.status = 'ASSIGNED'
            delivery.save()
            return Response({'status': 'Rider assigned successfully'})
        except RiderProfile.DoesNotExist:
            return Response({'error': 'Rider not found'}, status=status.HTTP_404_NOT_FOUND)
