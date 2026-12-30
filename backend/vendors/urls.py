from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    VendorViewSet, VendorSettlementViewSet, DistributorInvoiceViewSet,
    CategoryCommissionSlabViewSet, PartnerCategoryAgreementViewSet,
    PartnerApplicationViewSet, PartnerPortalDashboardView,
    PartnerProductProposalViewSet, PartnerBarcodeLookupView,
    PartnerPortalConfigView,
    PartnerAuthSendOTPView, PartnerAuthVerifyOTPView, PartnerAuthLoginView,
    PartnerAuthLoginWithOTPView, PartnerAuthRegisterView, PartnerAuthSetPasswordView
)

router = DefaultRouter()
router.register(r'vendors', VendorViewSet, basename='vendor')
router.register(r'settlements', VendorSettlementViewSet, basename='vendor-settlement')
router.register(r'distributor-invoices', DistributorInvoiceViewSet, basename='distributor-invoice')
router.register(r'commission-slabs', CategoryCommissionSlabViewSet, basename='commission-slab')
router.register(r'partner-agreements', PartnerCategoryAgreementViewSet, basename='partner-agreement')
router.register(r'partner-applications', PartnerApplicationViewSet, basename='partner-application')
router.register(r'proposals', PartnerProductProposalViewSet, basename='partner-proposal')

active_view = VendorViewSet.as_view({'get': 'active_list'})

urlpatterns = [
    path('active/', active_view, name='vendor-active-direct'),
    path('active_list/', active_view, name='vendor-active-list-direct'),
    path('partner-portal/config/', PartnerPortalConfigView.as_view(), name='partner-portal-config'),
    path('partner-portal/dashboard/', PartnerPortalDashboardView.as_view(), name='partner-portal-dashboard'),
    path('partner-portal/send-otp/', PartnerAuthSendOTPView.as_view(), name='partner-portal-send-otp'),
    path('partner-portal/verify-otp/', PartnerAuthVerifyOTPView.as_view(), name='partner-portal-verify-otp'),
    path('partner-portal/login/', PartnerAuthLoginView.as_view(), name='partner-portal-login'),
    path('partner-portal/login-otp/', PartnerAuthLoginWithOTPView.as_view(), name='partner-portal-login-otp'),
    path('partner-portal/register/', PartnerAuthRegisterView.as_view(), name='partner-portal-register'),
    path('partner-portal/set-password/', PartnerAuthSetPasswordView.as_view(), name='partner-portal-set-password'),
    path('partner-barcode-lookup/', PartnerBarcodeLookupView.as_view(), name='partner-barcode-lookup'),
    path('', include(router.urls)),
]


