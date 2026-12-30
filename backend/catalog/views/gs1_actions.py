import logging
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db.models import Q
from ..models import Product
from ..serializers import ProductSerializer

logger = logging.getLogger(__name__)


class Gs1ActionsMixin:
    @action(detail=False, methods=['get'], url_path='gs1-lookup')
    def gs1_lookup(self, request):
        if not self._is_staff_user(request.user):
            return Response({'error': 'Staff authorization required.'}, status=status.HTTP_403_FORBIDDEN)
        barcode = request.query_params.get('barcode', '').strip() or request.query_params.get('sku', '').strip()
        if not barcode:
            return Response({'error': 'Barcode or SKU parameter is required.'}, status=status.HTTP_400_BAD_REQUEST)

        from catalog.gs1_service import lookup_gs1_product_data
        try:
            data = lookup_gs1_product_data(barcode)
        except Exception as exc:
            return Response({'found': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if not data or not data.get('found'):
            return Response(
                {'found': False, 'message': (data or {}).get('error') or 'No GS1 record found for this barcode.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        existing = Product.objects.filter(Q(barcode=barcode) | Q(sku=barcode)).first()
        return Response({
            'found': True,
            'source': data.get('source'),
            'data': data,
            'already_in_catalog': existing is not None,
            'catalog_product_id': existing.id if existing else None
        })

    @action(detail=False, methods=['post'], url_path='gs1-onboard')
    def gs1_onboard(self, request):
        from core.permissions import IsCentralCatalogWriteOrReadOnly
        perm = IsCentralCatalogWriteOrReadOnly()
        if not perm.has_permission(request, self):
            return Response({'error': perm.message}, status=status.HTTP_403_FORBIDDEN)

        barcode = request.data.get('barcode', '').strip()
        if not barcode:
            return Response({'error': 'Barcode is required.'}, status=status.HTTP_400_BAD_REQUEST)

        category_id = request.data.get('category_id')
        store_id = request.data.get('store_id') or (request.user.store_id if request.user.is_authenticated and request.user.store else None)
        selling_price = request.data.get('selling_price')
        search_keywords = request.data.get('search_keywords') or ''
        custom_name = request.data.get('custom_name')

        from warehouse.models import Store
        from catalog.models import StoreProduct
        from catalog.gs1_service import onboard_product_from_gs1
        store_obj = Store.objects.filter(id=store_id).first() if store_id else None
        try:
            product = onboard_product_from_gs1(
                barcode=barcode,
                category_id=category_id,
                store=store_obj,
                selling_price=selling_price,
                search_keywords=search_keywords,
                name=custom_name,
                created_by=request.user,
            )
        except (ValueError, Exception) as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        store_prod = StoreProduct.objects.filter(product=product, store=store_obj).first() if store_obj else None
        serializer = ProductSerializer(product, context={'request': request})
        res_data = serializer.data
        if store_prod:
            res_data['store_price'] = store_prod.price
            res_data['discount'] = store_prod.discount
        return Response({'status': 'success', 'product': res_data}, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'], url_path='loose-create')
    def loose_create(self, request):
        from core.permissions import IsCentralCatalogWriteOrReadOnly
        perm = IsCentralCatalogWriteOrReadOnly()
        if not perm.has_permission(request, self):
            return Response({'error': perm.message}, status=status.HTTP_403_FORBIDDEN)

        name = request.data.get('name', '').strip()
        if not name:
            return Response({'error': 'Name is required for loose product.'}, status=status.HTTP_400_BAD_REQUEST)

        category_id = request.data.get('category_id')
        unit = request.data.get('unit', 'kg')
        net_quantity = request.data.get('net_quantity', 1.0)
        mrp = request.data.get('mrp', 0.0)
        store_id = request.data.get('store_id') or (request.user.store_id if request.user.is_authenticated and request.user.store else None)
        selling_price = request.data.get('selling_price')
        search_keywords = request.data.get('search_keywords', '')
        parent_product_id = request.data.get('parent_product_id')

        from warehouse.models import Store
        from catalog.models import StoreProduct
        from catalog.gs1_service import onboard_loose_product
        store_obj = Store.objects.filter(id=store_id).first() if store_id else None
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
        serializer = ProductSerializer(product, context={'request': request})
        res_data = serializer.data
        if store_prod:
            res_data['store_price'] = store_prod.price
            res_data['discount'] = store_prod.discount
        return Response({'status': 'success', 'product': res_data}, status=status.HTTP_201_CREATED)

