from django.urls import path, include
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView
from .admin_views import (
    AdminDashboardView, 
    AdminUserViewSet, 
    AdminOrderViewSet, 
    AdminProductViewSet,
    AdminFMCGMasterViewSet,
    AdminStoreViewSet,
    AdminInventoryViewSet,
    AdminStoreProductViewSet,
    AdminCategoryViewSet,
    AdminCollectionViewSet,
    AdminBrandViewSet,
    AdminBinViewSet,
    AdminBannerViewSet,
    AdminRiderViewSet,
    AdminDeliveryViewSet,
    AdminCouponViewSet,
    AdminPosDiscountTierViewSet,
    AdminPosLoyaltyMilestoneViewSet,
    AdminPosLoyaltyRedemptionViewSet,
    AdminPromotionalGiftCampaignViewSet,
    BulkCatalogImportView,
    BulkCatalogExportView,
    BulkFMCGImportView,
    BulkFMCGExportView,
    AdminCustomerReturnExchangeViewSet,
    AdminDeliveryZoneViewSet,
    AdminTransportExpenseViewSet,
    AdminExpenseCategoryViewSet,
    AdminStoreExpenseViewSet,
    AdminRecurringExpenseProfileViewSet,
    AdminMonthlyAccountReconciliationViewSet,
    AdminPOSShiftViewSet,
    AdminCashBankTransferViewSet,
    AdminStaffPayrollViewSet,
    AdminWalletViewSet,
    AdminAuditLogViewSet,
    TenantSettingsView,
    AdminClientConfigView,
    HqOverviewView,
    HqHierarchyView,
    HqStaffOverviewView,
)

router = DefaultRouter()
router.register(r'expense-categories', AdminExpenseCategoryViewSet, basename='admin-expense-category')
router.register(r'expenses', AdminStoreExpenseViewSet, basename='admin-store-expense')
router.register(r'recurring-expenses', AdminRecurringExpenseProfileViewSet, basename='admin-recurring-expense')
router.register(r'monthly-reconciliations', AdminMonthlyAccountReconciliationViewSet, basename='admin-monthly-reconciliation')
router.register(r'pos-shifts', AdminPOSShiftViewSet, basename='admin-pos-shift')
router.register(r'cash-transfers', AdminCashBankTransferViewSet, basename='admin-cash-transfer')
router.register(r'staff-payroll', AdminStaffPayrollViewSet, basename='admin-staff-payroll')
router.register(r'transport-expenses', AdminTransportExpenseViewSet, basename='admin-transport-expense')
router.register(r'users', AdminUserViewSet, basename='admin-user')
router.register(r'orders', AdminOrderViewSet, basename='admin-order')
router.register(r'returns', AdminCustomerReturnExchangeViewSet, basename='admin-return')
router.register(r'products', AdminProductViewSet, basename='admin-product')
router.register(r'skus', AdminProductViewSet, basename='admin-sku')
router.register(r'fmcg-master', AdminFMCGMasterViewSet, basename='admin-fmcg-master')
router.register(r'fmcg', AdminFMCGMasterViewSet, basename='admin-fmcg')
router.register(r'stores', AdminStoreViewSet, basename='admin-store')
router.register(r'delivery-zones', AdminDeliveryZoneViewSet, basename='admin-delivery-zone')
router.register(r'inventory', AdminInventoryViewSet, basename='admin-inventory')
router.register(r'pricing', AdminStoreProductViewSet, basename='admin-pricing')
router.register(r'categories', AdminCategoryViewSet, basename='admin-category')
router.register(r'collections', AdminCollectionViewSet, basename='admin-collection')
router.register(r'banners', AdminBannerViewSet, basename='admin-banner')
router.register(r'brands', AdminBrandViewSet, basename='admin-brand')
router.register(r'locations', AdminBinViewSet, basename='admin-location')

router.register(r'riders', AdminRiderViewSet, basename='admin-rider')
router.register(r'deliveries', AdminDeliveryViewSet, basename='admin-delivery')
router.register(r'coupons', AdminCouponViewSet, basename='admin-coupon')
router.register(r'pos-discount-tiers', AdminPosDiscountTierViewSet, basename='admin-pos-discount-tier')
router.register(r'pos-loyalty-milestones', AdminPosLoyaltyMilestoneViewSet, basename='admin-pos-loyalty-milestone')
router.register(r'pos-loyalty-redemptions', AdminPosLoyaltyRedemptionViewSet, basename='admin-pos-loyalty-redemption')
router.register(r'gift-campaigns', AdminPromotionalGiftCampaignViewSet, basename='admin-gift-campaign')
router.register(r'wallets', AdminWalletViewSet, basename='admin-wallet')
router.register(r'audit-logs', AdminAuditLogViewSet, basename='admin-audit-log')

from vendors.views import (
    VendorViewSet, VendorSettlementViewSet, DistributorInvoiceViewSet,
    CategoryCommissionSlabViewSet, PartnerCategoryAgreementViewSet, PartnerApplicationViewSet
)
from core.analytics_views import (
    AnalyticsOverviewView,
    AnalyticsBrandsView,
    AnalyticsCategoriesView,
    AnalyticsSKUsView,
    AnalyticsDiscountsView,
    AnalyticsVendorsView,
    AnalyticsAccountingView,
    AnalyticsExportView,
    AnalyticsGstReportView,
    AnalyticsCustomersReportView,
    AnalyticsInventoryHealthView,
    AnalyticsOperationsView,
)

router.register(r'vendors', VendorViewSet, basename='admin-vendor')
router.register(r'vendor-settlements', VendorSettlementViewSet, basename='admin-vendor-settlement')
router.register(r'settlements', VendorSettlementViewSet, basename='admin-settlement')
router.register(r'distributor-invoices', DistributorInvoiceViewSet, basename='admin-distributor-invoice')
router.register(r'commission-slabs', CategoryCommissionSlabViewSet, basename='admin-commission-slab')
router.register(r'partner-agreements', PartnerCategoryAgreementViewSet, basename='admin-partner-agreement')
router.register(r'partner-applications', PartnerApplicationViewSet, basename='admin-partner-application')


urlpatterns = [
    path('token/refresh/', TokenRefreshView.as_view(), name='admin-token-refresh'),
    path('client-config/', AdminClientConfigView.as_view(), name='admin-client-config'),
    path('tenant-settings/', TenantSettingsView.as_view(), name='admin-tenant-settings'),
    path('hq/overview/', HqOverviewView.as_view(), name='admin-hq-overview'),
    path('hq/hierarchy/', HqHierarchyView.as_view(), name='admin-hq-hierarchy'),
    path('hq/staff/', HqStaffOverviewView.as_view(), name='admin-hq-staff'),
    path('dashboard/', AdminDashboardView.as_view(), name='admin-dashboard'),
    path('analytics/overview/', AnalyticsOverviewView.as_view(), name='admin-analytics-overview'),
    path('analytics/brands/', AnalyticsBrandsView.as_view(), name='admin-analytics-brands'),
    path('analytics/categories/', AnalyticsCategoriesView.as_view(), name='admin-analytics-categories'),
    path('analytics/skus/', AnalyticsSKUsView.as_view(), name='admin-analytics-skus'),
    path('analytics/discounts/', AnalyticsDiscountsView.as_view(), name='admin-analytics-discounts'),
    path('analytics/vendors/', AnalyticsVendorsView.as_view(), name='admin-analytics-vendors'),
    path('analytics/accounting/', AnalyticsAccountingView.as_view(), name='admin-analytics-accounting'),
    path('analytics/gst/', AnalyticsGstReportView.as_view(), name='admin-analytics-gst'),
    path('analytics/customers/', AnalyticsCustomersReportView.as_view(), name='admin-analytics-customers'),
    path('analytics/inventory/', AnalyticsInventoryHealthView.as_view(), name='admin-analytics-inventory'),
    path('analytics/operations/', AnalyticsOperationsView.as_view(), name='admin-analytics-operations'),
    path('analytics/export/', AnalyticsExportView.as_view(), name='admin-analytics-export'),
    path('catalog/bulk_import/', BulkCatalogImportView.as_view(), name='admin-bulk-import'),
    path('catalog/bulk_import/template/', BulkCatalogImportView.as_view(), name='admin-bulk-import-template'),
    path('catalog/bulk_import/export/', BulkCatalogExportView.as_view(), name='admin-bulk-export'),
    path('fmcg-master/bulk_import/', BulkFMCGImportView.as_view(), name='admin-fmcg-bulk-import'),
    path('fmcg-master/bulk_import/template/', BulkFMCGImportView.as_view(), name='admin-fmcg-bulk-import-template'),
    path('fmcg-master/bulk_import/export/', BulkFMCGExportView.as_view(), name='admin-fmcg-bulk-export'),
    path('', include(router.urls)),
]
