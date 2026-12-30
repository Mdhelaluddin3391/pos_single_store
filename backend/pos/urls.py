from django.urls import include, path
from rest_framework.routers import DefaultRouter
from .views import PosCatalogOverviewView, PosItemViewSet, PosUnifiedCatalogView
from .offline_views import PosOfflineCatalogView, PosOfflineSyncView

router = DefaultRouter()
router.register(r'items', PosItemViewSet, basename='pos-item')

urlpatterns = [
    path('catalog/', PosUnifiedCatalogView.as_view(), name='pos-unified-catalog'),
    path('catalog-overview/', PosCatalogOverviewView.as_view(), name='pos-catalog-overview'),
    path('offline-catalog/', PosOfflineCatalogView.as_view(), name='pos-offline-catalog'),
    path('offline-sync/', PosOfflineSyncView.as_view(), name='pos-offline-sync'),
    path('', include(router.urls)),
]
