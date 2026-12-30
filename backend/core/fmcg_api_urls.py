from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .admin_views import AdminFMCGMasterViewSet

router = DefaultRouter()
router.register(r'', AdminFMCGMasterViewSet, basename='fmcg-api')

urlpatterns = [
    path('', include(router.urls)),
]

