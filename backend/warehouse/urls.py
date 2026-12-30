from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    TenantViewSet, StoreViewSet, ZoneViewSet, RackViewSet,
    ShelfViewSet, BinViewSet, StagingBinViewSet
)

router = DefaultRouter()
router.register(r'tenants', TenantViewSet, basename='tenant')
router.register(r'stores', StoreViewSet, basename='store')
router.register(r'zones', ZoneViewSet, basename='zone')
router.register(r'racks', RackViewSet, basename='rack')
router.register(r'shelves', ShelfViewSet, basename='shelf')
router.register(r'bins', BinViewSet, basename='bin')
router.register(r'staging-bins', StagingBinViewSet, basename='staging-bin')

urlpatterns = [
    path('', include(router.urls)),
]
