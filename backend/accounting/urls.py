from django.urls import path
from .views import (
    AccountLedgerView,
    AccountsListCreateView,
    FinancialStatementsView,
    JournalReverseView,
    JournalsListCreateView,
    ProductBarcodeDeleteView,
    ProductBarcodesView,
    SetSecurityPinView,
    SupplierReturnsView,
    SyncOperationsView,
    TrialBalanceView,
    VerifyManagerPinView,
)

urlpatterns = [
    path('accounts/', AccountsListCreateView.as_view(), name='accounting-accounts'),
    path('accounts/<str:code>/ledger/', AccountLedgerView.as_view(), name='accounting-account-ledger'),
    path('journals/', JournalsListCreateView.as_view(), name='accounting-journals'),
    path('journals/<int:pk>/reverse/', JournalReverseView.as_view(), name='accounting-journal-reverse'),
    path('sync-from-operations/', SyncOperationsView.as_view(), name='accounting-sync'),
    path('trial-balance/', TrialBalanceView.as_view(), name='accounting-trial-balance'),
    path('statements/', FinancialStatementsView.as_view(), name='accounting-statements'),
    path('security/set-pin/', SetSecurityPinView.as_view(), name='security-set-pin'),
    path('security/verify-pin/', VerifyManagerPinView.as_view(), name='security-verify-pin'),
    path('barcodes/', ProductBarcodesView.as_view(), name='multi-barcodes'),
    path('barcodes/<int:pk>/', ProductBarcodeDeleteView.as_view(), name='multi-barcodes-delete'),
    path('supplier-returns/', SupplierReturnsView.as_view(), name='supplier-returns'),
]
