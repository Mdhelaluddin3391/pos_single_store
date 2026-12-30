
from django.db.models import Q
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from exidash_backend.pagination import AdminPagination
from catalog.models import Product, GS1MasterProduct
from warehouse.models import Store
from core.admin_serializers import AdminFMCGMasterDetailSerializer, AdminFMCGSourceRecordSerializer
from core.permissions import (
    IsManagerOrAdmin,
    IsCentralCatalogWriteOrReadOnly,
    IsCentralCatalogManagerOrReadOnly,
)
from core.utils.stores import parse_store_id

from .catalog import _filter_admin_product_queryset


class AdminFMCGMasterViewSet(viewsets.ModelViewSet):
    """
    FMCG Master Registry ViewSet (pure GS1 product identity + dynamic sections + source import history).
    """
    permission_classes = [IsCentralCatalogWriteOrReadOnly]
    queryset = (
        GS1MasterProduct.objects.all()
        .prefetch_related('sections', 'source_records')
        .order_by('-updated_at')
    )
    serializer_class = AdminFMCGMasterDetailSerializer
    pagination_class = AdminPagination

    def get_queryset(self):
        from core.utils.tenant_scope import filter_queryset_by_tenant
        qs = filter_queryset_by_tenant(self.queryset.all(), self.request)
        q = self.request.query_params.get('q') or self.request.query_params.get('search')
        barcode = self.request.query_params.get('barcode') or self.request.query_params.get('gtin')
        brand = self.request.query_params.get('brand') or self.request.query_params.get('brand_name')
        gs1_cat = self.request.query_params.get('gs1_category') or self.request.query_params.get('category')
        source = self.request.query_params.get('source')
        source_status = self.request.query_params.get('source_verification_status')
        is_veg = self.request.query_params.get('is_veg')
        is_food = self.request.query_params.get('is_food')

        if q:
            clean_q = q.strip()
            qs = qs.filter(
                Q(name__icontains=clean_q)
                | Q(gtin__icontains=clean_q)
                | Q(brand_name__icontains=clean_q)
                | Q(gs1_category__icontains=clean_q)
                | Q(gs1_subcategory__icontains=clean_q)
                | Q(manufacturer__icontains=clean_q)
            )
        if barcode:
            qs = qs.filter(gtin__icontains=barcode.strip())
        if brand:
            qs = qs.filter(brand_name__icontains=brand.strip())
        if gs1_cat:
            qs = qs.filter(Q(gs1_category__icontains=gs1_cat.strip()) | Q(category_name__icontains=gs1_cat.strip()))
        if source:
            sources = [s.strip() for s in str(source).split(',') if s.strip()]
            if len(sources) == 1:
                qs = qs.filter(source=sources[0])
            elif sources:
                qs = qs.filter(source__in=sources)
        if source_status:
            qs = qs.filter(source_verification_status=source_status)
        if is_veg is not None and str(is_veg).lower() in ('true', 'false'):
            qs = qs.filter(is_veg=str(is_veg).lower() == 'true')
        if is_food is not None and str(is_food).lower() in ('true', 'false'):
            qs = qs.filter(is_food=str(is_food).lower() == 'true')
        return qs

    def perform_create(self, serializer):
        from core.utils.tenant_scope import resolve_create_tenant
        master = serializer.save(tenant=resolve_create_tenant(self.request))
        from catalog.gs1_service import update_fmcg_manual_fields, CORE_TRACKED_FIELDS
        core_updates = {f: getattr(master, f) for f in CORE_TRACKED_FIELDS if getattr(master, f, None) not in (None, '', [])}
        master.field_sources = {f: 'MANUAL' for f in core_updates}
        master.source = master.source or 'MANUAL_ENTRY'
        if master.source == 'GS1_DATAKART' and not master.last_synced_at:
            master.source = 'MANUAL_ENTRY'
        master.save(update_fields=['field_sources', 'source'])
        sections_payload = self.request.data.get('sections')
        if isinstance(sections_payload, list):
            update_fmcg_manual_fields(master, section_updates=sections_payload)

    def perform_update(self, serializer):
        instance = serializer.instance
        from catalog.gs1_service import update_fmcg_manual_fields, CORE_TRACKED_FIELDS
        before = {f: getattr(instance, f) for f in CORE_TRACKED_FIELDS}
        master = serializer.save()
        changed_core = {
            f: getattr(master, f)
            for f in CORE_TRACKED_FIELDS
            if before.get(f) != getattr(master, f)
        }
        if changed_core:
            fs = dict(master.field_sources or {})
            for f in changed_core:
                fs['gs1_category' if f == 'category_name' else f] = 'MANUAL'
            master.field_sources = fs
            master.save(update_fields=['field_sources'])
        sections_payload = self.request.data.get('sections')
        if isinstance(sections_payload, list):
            update_fmcg_manual_fields(master, section_updates=sections_payload)

    @action(detail=False, methods=['get'], url_path='provider-status')
    def provider_status(self, request):
        from catalog.gs1_providers import resolve_gs1_provider, GS1ProviderError
        try:
            provider = resolve_gs1_provider()
            return Response(provider.provider_status())
        except GS1ProviderError as exc:
            return Response({'provider': None, 'configured': False, 'error': str(exc)}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='create-sku')
    def create_sku(self, request, pk=None):
        """
        Blind auto-SKU creation is disabled. Explicit registration requires an existing Store Category
        and creates a DRAFT SKU via the manual SKU registration workflow.
        """
        category_id = request.data.get('category_id')
        if not category_id:
            return Response(
                {
                    'error': (
                        'Blind auto-SKU creation is disabled. Register SKUs separately from SKU Management '
                        'with an explicitly selected internal Store Category.'
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        master = self.get_object()
        existing = Product.objects.filter(Q(gs1_record=master) | Q(barcode=master.gtin)).first()
        if existing:
            return Response(
                {
                    'status': 'exists',
                    'message': f'Retail SKU already exists for GTIN {master.gtin} (SKU #{existing.id}).',
                    'product_id': existing.id,
                },
                status=status.HTTP_409_CONFLICT,
            )

        from warehouse.models import Store
        from catalog.gs1_service import onboard_product_from_gs1
        store_id = request.data.get('store_id') or getattr(request.user, 'store_id', None)
        store_obj = Store.objects.filter(id=store_id).first() if store_id else None
        try:
            product = onboard_product_from_gs1(
                barcode=master.gtin,
                category_id=category_id,
                store=store_obj,
                selling_price=request.data.get('selling_price'),
                purchase_price=request.data.get('purchase_price'),
                search_keywords=request.data.get('search_keywords') or '',
                name=request.data.get('display_name') or master.name,
                created_by=request.user,
            )
        except (ValueError, Exception) as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'status': 'success',
                'message': f"Draft SKU '{product.name}' created from FMCG Master.",
                'product_id': product.id,
                'sku_status': product.sku_status,
            },
            status=status.HTTP_201_CREATED,
        )

    @action(detail=False, methods=['post'], url_path='fetch-gs1')
    def fetch_gs1(self, request):
        """
        Fetch GS1 data preview from the configured provider WITHOUT automatically mutating DB unless `save=true`.
        """
        gtin = (request.data.get('gtin') or request.data.get('barcode') or '').strip()
        save_flag = str(request.data.get('save', '')).lower() in ('true', '1', 'yes')
        if not gtin:
            return Response({'error': 'GTIN / barcode is required.'}, status=status.HTTP_400_BAD_REQUEST)

        from catalog.gs1_providers import (
            GS1AuthError,
            GS1ConfigurationError,
            GS1NotFoundError,
            GS1ProviderError,
            GS1RateLimitError,
            GS1ValidationError,
        )
        from catalog.gs1_service import fetch_fmcg_preview_from_provider, save_or_update_fmcg_from_provider

        try:
            preview = fetch_fmcg_preview_from_provider(gtin)
        except GS1ValidationError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except GS1NotFoundError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except GS1ConfigurationError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except GS1RateLimitError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        except (GS1AuthError, GS1ProviderError) as exc:
            return Response({'error': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

        if save_flag:
            accept_diff_keys = request.data.get('accept_diff_keys')
            master, created, source_record, diff_summary = save_or_update_fmcg_from_provider(
                preview['normalized'],
                user=request.user,
                accept_diff_keys=accept_diff_keys,
            )
            return Response(
                {
                    'status': 'success',
                    'saved': True,
                    'created': created,
                    'message': f"FMCG Master record {'created' if created else 'updated'} for GTIN {master.gtin}.",
                    'master': self.get_serializer(master).data,
                    'source_record': AdminFMCGSourceRecordSerializer(source_record).data if source_record else None,
                    'diff_summary': diff_summary,
                },
                status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
            )

        return Response({'status': 'preview', 'saved': False, **preview}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='import')
    def import_fmcg(self, request):
        """
        Save GS1 preview payload (or fetch by GTIN and save) into FMCG Master with full dynamic sections
        and append-only FMCGSourceRecord history. Never creates SKUs or Store Categories.
        """
        from catalog.gs1_providers import GS1NotFoundError, GS1ProviderError, GS1ValidationError
        from catalog.gs1_service import fetch_fmcg_preview_from_provider, save_or_update_fmcg_from_provider

        normalized = request.data.get('normalized')
        accept_diff_keys = request.data.get('accept_diff_keys')
        gtin = (request.data.get('gtin') or request.data.get('barcode') or '').strip()

        if not isinstance(normalized, dict) or not normalized.get('gtin'):
            if not gtin:
                return Response({'error': 'Provide `gtin` or `normalized` preview payload.'}, status=status.HTTP_400_BAD_REQUEST)
            try:
                preview = fetch_fmcg_preview_from_provider(gtin)
                normalized = preview['normalized']
            except GS1ValidationError as exc:
                return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            except GS1NotFoundError as exc:
                return Response({'error': str(exc)}, status=status.HTTP_404_NOT_FOUND)
            except GS1ProviderError as exc:
                return Response({'error': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

        try:
            master, created, source_record, diff_summary = save_or_update_fmcg_from_provider(
                normalized,
                user=request.user,
                accept_diff_keys=accept_diff_keys,
            )
        except GS1ValidationError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'status': 'success',
                'created': created,
                'message': f"Saved '{master.name}' into FMCG Master.",
                'master': self.get_serializer(master).data,
                'source_record': AdminFMCGSourceRecordSerializer(source_record).data if source_record else None,
                'diff_summary': diff_summary,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(detail=False, methods=['get'], url_path=r'gtin/(?P<gtin>[0-9A-Za-z_-]+)')
    def by_gtin(self, request, gtin=None):
        clean_gtin = str(gtin or '').strip()
        master = self.get_queryset().filter(gtin=clean_gtin).first()
        if not master:
            return Response({'error': f"FMCG Master record not found for GTIN {clean_gtin}."}, status=status.HTTP_404_NOT_FOUND)
        return Response(self.get_serializer(master).data)

    @action(detail=True, methods=['get'], url_path='history')
    def history(self, request, pk=None):
        master = self.get_object()
        records = master.source_records.select_related('imported_by').all().order_by('-imported_at', '-id')
        return Response(AdminFMCGSourceRecordSerializer(records, many=True).data)

    @action(detail=True, methods=['post'], url_path='accept-diff')
    def accept_diff(self, request, pk=None):
        master = self.get_object()
        rec_id = request.data.get('source_record_id')
        if not rec_id:
            return Response({'error': 'source_record_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        source_record = master.source_records.filter(id=rec_id).first()
        if not source_record:
            return Response({'error': 'Source import record not found for this FMCG product.'}, status=status.HTTP_404_NOT_FOUND)
        field_keys = request.data.get('field_keys')
        from catalog.gs1_service import accept_fmcg_diff
        updated = accept_fmcg_diff(master, source_record, field_keys=field_keys)
        return Response({'status': 'success', 'master': self.get_serializer(updated).data})

    @action(detail=True, methods=['get', 'patch', 'put'], url_path='sections')
    def sections(self, request, pk=None):
        master = self.get_object()
        if request.method == 'GET':
            from catalog.gs1_service import serialize_fmcg_sections
            return Response(serialize_fmcg_sections(master))

        sections_payload = request.data.get('sections')
        if not isinstance(sections_payload, list):
            return Response({'error': '`sections` must be a list of section objects.'}, status=status.HTTP_400_BAD_REQUEST)

        from catalog.gs1_service import update_fmcg_manual_fields
        update_fmcg_manual_fields(master, section_updates=sections_payload)
        return Response({'status': 'success', 'master': self.get_serializer(master).data})


class BulkCatalogImportView(APIView):
    """
    POST  /api/admin/catalog/bulk_import/         → Upload .xlsx / .csv file to import SKU products
    GET   /api/admin/catalog/bulk_import/template/ → Download the 56-column Excel template + Valid Store Categories
    """
    permission_classes = [IsCentralCatalogManagerOrReadOnly]

    def get(self, request):
        from catalog.bulk_io import build_sku_template_response
        return build_sku_template_response()

    def post(self, request):
        from catalog.bulk_io import process_sku_bulk_import
        try:
            result = process_sku_bulk_import(
                request.FILES.get('file'),
                user=request.user,
                store_id=parse_store_id(request.data.get('store_id')),
            )
            return Response(result, status=status.HTTP_200_OK)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class BulkCatalogExportView(APIView):
    """
    GET /api/admin/catalog/bulk_import/export/
    Exports Master Catalog SKU products (optionally filtered by q, category_id, brand_id, sku_status, etc.)
    into an Excel (.xlsx) file matching the symmetrical Bulk SKU Import format.
    """
    permission_classes = [IsCentralCatalogManagerOrReadOnly]

    def get(self, request):
        from catalog.bulk_io import build_sku_export_response
        from core.utils.tenant_scope import filter_queryset_by_tenant

        qs = _filter_admin_product_queryset(filter_queryset_by_tenant(Product.objects.all(), request), request.query_params)
        return build_sku_export_response(request, queryset=qs)


class BulkFMCGImportView(APIView):
    """
    POST  /api/admin/fmcg-master/bulk_import/          → Upload .xlsx or .csv to import FMCG Master records ONLY
    GET   /api/admin/fmcg-master/bulk_import/template/ → Download FMCG Master Excel template
    """
    permission_classes = [IsCentralCatalogManagerOrReadOnly]

    def get(self, request):
        from catalog.bulk_io import build_fmcg_template_response
        return build_fmcg_template_response()

    def post(self, request):
        from catalog.bulk_io import process_fmcg_bulk_import
        try:
            result = process_fmcg_bulk_import(
                request.FILES.get('file'),
                auto_create_sku=False,
                user=request.user,
            )
            return Response(result, status=status.HTTP_200_OK)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class BulkFMCGExportView(APIView):
    """
    GET /api/admin/fmcg-master/bulk_import/export/
    Exports FMCG Master records into an Excel (.xlsx) file matching FMCG Bulk Import format.
    """
    permission_classes = [IsCentralCatalogManagerOrReadOnly]

    def get(self, request):
        from catalog.bulk_io import build_fmcg_export_response
        qs = GS1MasterProduct.objects.prefetch_related('sections').all().order_by('-updated_at')
        q = request.query_params.get('q') or request.query_params.get('search')
        source = request.query_params.get('source')
        gs1_category = request.query_params.get('gs1_category')
        source_status = request.query_params.get('source_verification_status')
        if q:
            clean_q = q.strip()
            qs = qs.filter(
                Q(name__icontains=clean_q)
                | Q(gtin__icontains=clean_q)
                | Q(brand_name__icontains=clean_q)
                | Q(gs1_category__icontains=clean_q)
                | Q(manufacturer__icontains=clean_q)
            )
        if source:
            sources = [s.strip() for s in str(source).split(',') if s.strip()]
            if len(sources) == 1:
                qs = qs.filter(source=sources[0])
            elif sources:
                qs = qs.filter(source__in=sources)
        if gs1_category:
            qs = qs.filter(Q(gs1_category__icontains=gs1_category.strip()) | Q(category_name__icontains=gs1_category.strip()))
        if source_status:
            qs = qs.filter(source_verification_status=source_status)
        return build_fmcg_export_response(qs)
