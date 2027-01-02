from django.urls import path
from .views import HealthCheckView

# Single-Store POS Core Utilities (legacy online delivery-estimate routes removed)
urlpatterns = [
    path('health/', HealthCheckView.as_view(), name='health-check'),
]
