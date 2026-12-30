from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import RiderProfileViewSet, DeliveryViewSet, EarningsSummaryView

router = DefaultRouter()
router.register(r'riders', RiderProfileViewSet, basename='rider')
router.register(r'deliveries', DeliveryViewSet, basename='delivery')

urlpatterns = [
    path('earnings/summary/', EarningsSummaryView.as_view(), name='earnings-summary'),
    path('', include(router.urls)),
]

