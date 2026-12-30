from django.db import transaction
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response
from core.permissions import IsEmployee, IsManagerOrAdmin, IsSuperAdminOrAdmin, IsInventoryOrAdmin, IsPickerOrWarehouse
from core.permissions import IsPlatformAdmin
from core.utils.stores import (
    get_user_allowed_store_ids,
    parse_store_id,
    save_store_for_user,
    user_can_access_store,
)
from .models import Tenant, Store, Zone, Rack, Shelf, Bin, StagingBin
from .serializers import (
    TenantSerializer, StoreSerializer, ZoneSerializer, RackSerializer,
    ShelfSerializer, BinSerializer, StagingBinSerializer
)


class _StoreScopedWarehouseMixin:
    store_lookup = 'store_id'

    def get_permissions(self):
        if self.request.method in SAFE_METHODS:
            return [IsPickerOrWarehouse()]
        return [IsInventoryOrAdmin()]

    def _scope_qs(self, qs):
        user = self.request.user
        allowed = get_user_allowed_store_ids(user)
        if allowed is not None:
            if not allowed:
                return qs.none()
            qs = qs.filter(**{f"{self.store_lookup}__in": allowed})
        req_sid = parse_store_id(self.request.query_params.get('store_id') or self.request.query_params.get('store'))
        if req_sid:
            if allowed is not None and req_sid not in allowed:
                return qs.none()
            qs = qs.filter(**{self.store_lookup: req_sid})
        return qs


class StoreViewSet(_StoreScopedWarehouseMixin, viewsets.ModelViewSet):
    queryset = Store.objects.all()
    serializer_class = StoreSerializer
    store_lookup = 'id'

    def get_permissions(self):
        if self.action in ('create', 'destroy'):
            return [IsSuperAdminOrAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        return self._scope_qs(super().get_queryset().order_by('id'))

    def create(self, request, *args, **kwargs):
        from core.utils.stores import is_global_admin, resolve_user_tenant_id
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
                {'error': err_msg, 'code': 'PLAN_LIMIT_REACHED'},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        save_store_for_user(serializer, self.request.user)

    def perform_update(self, serializer):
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

    @action(detail=True, methods=['post'], url_path='generate-bulk-locations', permission_classes=[IsInventoryOrAdmin])
    def generate_bulk_locations(self, request, pk=None):
        store = self.get_object()
        if not user_can_access_store(request.user, store.id):
            raise PermissionDenied('Unauthorized for this store.')
        zone_name = request.data.get('zone_name')
        zone_code = request.data.get('zone_code')
        rack_number = request.data.get('rack_number')
        try:
            rack_num_int = int(rack_number)
            shelves_count = int(request.data.get('shelves', 1))
            bins_per_shelf = int(request.data.get('bins_per_shelf', 1))
        except (TypeError, ValueError):
            return Response({"error": "rack_number, shelves, and bins_per_shelf must be integers"}, status=status.HTTP_400_BAD_REQUEST)

        if not all([zone_name, zone_code]) or rack_num_int < 1 or shelves_count < 1 or shelves_count > 26 or bins_per_shelf < 1 or bins_per_shelf > 100:
            return Response({"error": "Valid zone/rack fields, positive rack_number, 1-26 shelves, and 1-100 bins per shelf are required."}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            zone, _ = Zone.objects.get_or_create(store=store, code=zone_code, defaults={'name': zone_name})
            rack, _ = Rack.objects.get_or_create(zone=zone, rack_number=rack_num_int)

            shelf_codes = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
            for i in range(shelves_count):
                shelf_code = shelf_codes[i] if i < len(shelf_codes) else f"S{i+1}"
                shelf, _ = Shelf.objects.get_or_create(rack=rack, shelf_code=shelf_code, defaults={'level': i + 1})

                for j in range(1, bins_per_shelf + 1):
                    Bin.objects.get_or_create(shelf=shelf, bin_number=j)

        return Response({"status": "Bulk locations generated successfully"})


class TenantViewSet(viewsets.ModelViewSet):
    queryset = Tenant.objects.all()
    serializer_class = TenantSerializer
    permission_classes = [IsPlatformAdmin]
    http_method_names = ['get', 'post', 'put', 'patch', 'head', 'options']


class ZoneViewSet(_StoreScopedWarehouseMixin, viewsets.ModelViewSet):
    queryset = Zone.objects.all()
    serializer_class = ZoneSerializer
    store_lookup = 'store_id'

    def get_queryset(self):
        return self._scope_qs(super().get_queryset())

    def perform_create(self, serializer):
        store = serializer.validated_data.get('store')
        if store and not user_can_access_store(self.request.user, store.id):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()

    def perform_update(self, serializer):
        store = serializer.validated_data.get('store', serializer.instance.store)
        if not user_can_access_store(self.request.user, serializer.instance.store_id) or (store and not user_can_access_store(self.request.user, store.id)):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()


class RackViewSet(_StoreScopedWarehouseMixin, viewsets.ModelViewSet):
    queryset = Rack.objects.select_related('zone').all()
    serializer_class = RackSerializer
    store_lookup = 'zone__store_id'

    def get_queryset(self):
        qs = self._scope_qs(super().get_queryset())
        zone_id = self.request.query_params.get('zone_id')
        if zone_id and str(zone_id).isdigit():
            qs = qs.filter(zone_id=int(zone_id))
        return qs

    def perform_create(self, serializer):
        zone = serializer.validated_data.get('zone')
        if zone and not user_can_access_store(self.request.user, zone.store_id):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()

    def perform_update(self, serializer):
        zone = serializer.validated_data.get('zone', serializer.instance.zone)
        if not user_can_access_store(self.request.user, serializer.instance.zone.store_id) or (zone and not user_can_access_store(self.request.user, zone.store_id)):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()


class ShelfViewSet(_StoreScopedWarehouseMixin, viewsets.ModelViewSet):
    queryset = Shelf.objects.select_related('rack__zone').all()
    serializer_class = ShelfSerializer
    store_lookup = 'rack__zone__store_id'

    def get_queryset(self):
        qs = self._scope_qs(super().get_queryset())
        rack_id = self.request.query_params.get('rack_id')
        if rack_id and str(rack_id).isdigit():
            qs = qs.filter(rack_id=int(rack_id))
        return qs

    def perform_create(self, serializer):
        rack = serializer.validated_data.get('rack')
        if rack and not user_can_access_store(self.request.user, rack.zone.store_id):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()

    def perform_update(self, serializer):
        rack = serializer.validated_data.get('rack', serializer.instance.rack)
        if not user_can_access_store(self.request.user, serializer.instance.rack.zone.store_id) or (rack and not user_can_access_store(self.request.user, rack.zone.store_id)):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()


class BinViewSet(_StoreScopedWarehouseMixin, viewsets.ModelViewSet):
    queryset = Bin.objects.select_related('shelf__rack__zone__store').all()
    serializer_class = BinSerializer
    store_lookup = 'shelf__rack__zone__store_id'

    def get_queryset(self):
        qs = self._scope_qs(Bin.objects.select_related('shelf__rack__zone__store'))
        shelf_id = self.request.query_params.get('shelf_id')
        if shelf_id and str(shelf_id).isdigit():
            qs = qs.filter(shelf_id=int(shelf_id))
        return qs

    def perform_create(self, serializer):
        shelf = serializer.validated_data.get('shelf')
        if shelf and not user_can_access_store(self.request.user, shelf.rack.zone.store_id):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()

    def perform_update(self, serializer):
        shelf = serializer.validated_data.get('shelf', serializer.instance.shelf)
        if not user_can_access_store(self.request.user, serializer.instance.shelf.rack.zone.store_id) or (shelf and not user_can_access_store(self.request.user, shelf.rack.zone.store_id)):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()


class StagingBinViewSet(_StoreScopedWarehouseMixin, viewsets.ModelViewSet):
    queryset = StagingBin.objects.all()
    serializer_class = StagingBinSerializer
    store_lookup = 'store_id'

    def get_queryset(self):
        return self._scope_qs(super().get_queryset())

    def perform_create(self, serializer):
        store = serializer.validated_data.get('store')
        if store and not user_can_access_store(self.request.user, store.id):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()

    def perform_update(self, serializer):
        store = serializer.validated_data.get('store', serializer.instance.store)
        if not user_can_access_store(self.request.user, serializer.instance.store_id) or (store and not user_can_access_store(self.request.user, store.id)):
            raise PermissionDenied('Unauthorized for this store.')
        serializer.save()
