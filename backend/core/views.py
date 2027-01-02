from rest_framework import views, status, permissions
from rest_framework.response import Response

class DeliveryEstimateView(views.APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        lat = request.query_params.get('lat')
        lng = request.query_params.get('lng')
        total_raw = request.query_params.get('total')
        try:
            total_amount = float(total_raw) if total_raw is not None and str(total_raw).strip() != '' else 0.0
        except (ValueError, TypeError):
            total_amount = 0.0

        if not lat or not lng:
            return Response({'error': 'lat and lng are required'}, status=status.HTTP_400_BAD_REQUEST)

        from .utils.delivery import calculate_delivery_info
        try:
            info = calculate_delivery_info(float(lat), float(lng), total_amount)
            store = info['closest_store']
            is_closed = info.get('is_store_closed', False)
            return Response({
                'delivery_fee': info['base_delivery_fee'],
                'surge_fee': info['surge_fee'],
                'total_delivery_fee': info['delivery_fee'],
                'delivery_time_minutes': info['delivery_time_minutes'],
                'delivery_time_estimate': info['delivery_time_estimate'],
                'store_id': store.id if (store and not is_closed) else None,
                'distance_km': info.get('distance_km'),
                'is_serviceable': store is not None and not is_closed,
                'is_store_closed': is_closed,
                'closure_info': info.get('closure_info'),
                'zone_id': info.get('zone_id'),
                'zone_name': info.get('zone_name'),
            })
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

class DefaultLocationView(views.APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        from warehouse.models import Store
        qs = Store.objects.filter(is_active=True, store_type='DARK_STORE', tenant__is_active=True)
        tenant_slug = (request.query_params.get('tenant') or '').strip()
        if tenant_slug:
            qs = qs.filter(tenant__slug=tenant_slug)
        store = qs.first()
        if not store or store.latitude is None or store.longitude is None:
            return Response({
                'has_store': False,
                'online_enabled': False,
                'store': None
            })
        
        # Derive readable area/city from address if available
        addr_parts = [p.strip() for p in store.address.split(',') if p.strip()]
        short_city = addr_parts[-2] if len(addr_parts) >= 2 else (addr_parts[0] if addr_parts else store.name)

        from core.utils.delivery import get_store_operational_status
        op_status = get_store_operational_status(store)

        return Response({
            'has_store': True,
            'online_enabled': True,
            'store_id': store.id,
            'store_name': store.name,
            'address': store.address,
            'city': short_city,
            'lat': float(store.latitude),
            'lng': float(store.longitude),
            'delivery_radius_km': float(store.delivery_radius_km) if store.delivery_radius_km else 5.0,
            'is_store_closed': op_status['is_closed'],
            'closure_info': op_status,
        })

class HealthCheckView(views.APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = []

    def get(self, request):
        from django.utils import timezone
        from django.db import connection
        from django.core.cache import cache

        checks = {
            'database': 'unknown',
            'cache': 'unknown',
        }
        is_healthy = True

        # 1. PostgreSQL Live Connection Verification
        from django.conf import settings as django_settings
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1;")
                row = cursor.fetchone()
                checks['database'] = 'connected' if row and row[0] == 1 else 'unexpected_result'
        except Exception as e:
            checks['database'] = f'error: {str(e)}' if django_settings.DEBUG else 'unavailable'
            is_healthy = False

        # 2. Redis Cache Ping Verification
        try:
            cache.set('_health_ping', 'ok', timeout=5)
            val = cache.get('_health_ping')
            checks['cache'] = 'connected' if val == 'ok' else 'unresponsive'
        except Exception as e:
            checks['cache'] = f'error: {str(e)}' if django_settings.DEBUG else 'unavailable'
            is_healthy = False

        http_status = status.HTTP_200_OK if is_healthy else status.HTTP_503_SERVICE_UNAVAILABLE
        return Response({
            'status': 'healthy' if is_healthy else 'degraded',
            'server': 'online',
            'timestamp': timezone.now().isoformat(),
            'components': checks,
        }, status=http_status)
