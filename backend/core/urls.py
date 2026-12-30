from django.urls import path
from .views import DeliveryEstimateView, DefaultLocationView, HealthCheckView

urlpatterns = [
    path('health/', HealthCheckView.as_view(), name='health-check'),
    path('delivery-estimate/', DeliveryEstimateView.as_view(), name='delivery-estimate'),
    path('default-location/', DefaultLocationView.as_view(), name='default-location'),
]
