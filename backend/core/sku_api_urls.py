from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .admin_views import AdminProductViewSet

router = DefaultRouter()
router.register(r'', AdminProductViewSet, basename='sku-api')

urlpatterns = [
    path('', include(router.urls)),
]

