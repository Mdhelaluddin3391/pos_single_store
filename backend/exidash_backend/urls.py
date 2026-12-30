from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.views.generic import RedirectView
from core.views import HealthCheckView

urlpatterns = [
    # Health checks
    path('api/health/', HealthCheckView.as_view(), name='root-health-check'),
    # Built-in Django admin site is disabled - redirect to ExiDash Web Admin (admin_web)
    path('admin/', RedirectView.as_view(url=getattr(settings, 'ADMIN_URL', 'http://localhost:5175/'), permanent=False)),
    path('api/auth/', include('users.urls')),
    path('api/catalog/', include('catalog.urls')),
    path('api/pos/', include('pos.urls')),
    path('api/orders/', include('orders.urls')),
    path('api/core/', include('core.urls')),
    path('api/store/', include('warehouse.urls')),
    path('api/inventory/', include('inventory.urls')),
    path('api/vendors/', include('vendors.urls')),
    path('api/delivery/', include('delivery.urls')),
    path('api/admin/', include('core.admin_urls')),
    path('api/fmcg/', include('core.fmcg_api_urls')),
    path('api/skus/', include('core.sku_api_urls')),
    path('api/saas/', include('saas.urls')),
    path('api/accounting/', include('accounting.urls')),
    # Public Digital E-Bill & Verified Receipt (Independent of customer_app and store_app)
    path('', include('digital_receipt.urls')),
]

from django.views.static import serve
from django.urls import re_path

if not getattr(settings, 'USE_S3', False):
    urlpatterns += [
        re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
    ]
