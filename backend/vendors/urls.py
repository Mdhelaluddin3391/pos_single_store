from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    VendorViewSet,
    VendorSettlementViewSet,
    DistributorInvoiceViewSet,
    CategoryCommissionSlabViewSet,
    PartnerCategoryAgreementViewSet,
)

router = DefaultRouter()
router.register(r'vendors', VendorViewSet, basename='vendor')
router.register(r'settlements', VendorSettlementViewSet, basename='vendor-settlement')
router.register(r'distributor-invoices', DistributorInvoiceViewSet, basename='distributor-invoice')
router.register(r'commission-slabs', CategoryCommissionSlabViewSet, basename='commission-slab')
router.register(r'partner-agreements', PartnerCategoryAgreementViewSet, basename='partner-agreement')

active_view = VendorViewSet.as_view({'get': 'active_list'})

urlpatterns = [
    path('active/', active_view, name='vendor-active-direct'),
    path('active_list/', active_view, name='vendor-active-list-direct'),
    path('', include(router.urls)),
]
