from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    OrderViewSet, PickTaskViewSet, PackageViewSet, CartViewSet, CouponViewSet, 
    POSRemoteScanView, POSDisplaySyncView, STORECustomerReturnLookupView, STORECustomerReturnProcessView,
    PosTerminalViewSet,
)
from .returns_views import ReturnTaskViewSet

router = DefaultRouter()
router.register(r'terminals', PosTerminalViewSet, basename='pos-terminal')
router.register(r'coupons', CouponViewSet, basename='coupon')
router.register(r'returns', ReturnTaskViewSet, basename='return')
router.register(r'picktasks', PickTaskViewSet, basename='picktask')
router.register(r'packages', PackageViewSet, basename='package')
router.register(r'cart', CartViewSet, basename='cart')
from .views import PosCustomerViewSet
router.register(r'pos_customers', PosCustomerViewSet, basename='pos_customer')
router.register(r'', OrderViewSet, basename='order')

urlpatterns = [
    path('pos_remote_scan/', POSRemoteScanView.as_view(), name='pos-remote-scan'),
    path('pos_display_sync/', POSDisplaySyncView.as_view(), name='pos-display-sync'),
    path('customer_returns/lookup/', STORECustomerReturnLookupView.as_view(), name='store-customer-return-lookup'),
    path('customer_returns/process/', STORECustomerReturnProcessView.as_view(), name='store-customer-return-process'),
    path('', include(router.urls)),
]
