from django.urls import path, include
from rest_framework_simplejwt.views import TokenRefreshView
from .views import (
    LoginView, VerifyOTPView, AddressViewSet, WishlistViewSet,
    AdminLoginView, GoogleAdminLoginView, GoogleAuthRegisterView, DeleteAccountRequestView, SwitchStoreView, CurrentUserView,
    SetupStatusView, BootstrapSuperAdminView, AcceptTermsView, WorkspaceBrandingView,
    SelfProfileUpdateView, ChangePasswordView, LogoutAllSessionsView,
    ForgotPasswordRequestView, ForgotPasswordConfirmView,
    CustomerWalletView, WalletTopupInitiateView, WalletTopupVerifyView,
)
from .store_pairing_views import (
    GenerateStorePairingOTPView,
    StoreAppPairLoginView,
    PairDeviceAuthenticatedView,
    ReassignPairedDeviceView,
    PairedDevicesListView,
    RevokePairedDeviceView,
    StoreCountersView,
    CloseTerminalSessionView,
    StoreAwareTokenRefreshView,
)
from rest_framework.routers import DefaultRouter

router = DefaultRouter()
router.register(r'addresses', AddressViewSet, basename='address')
router.register(r'wishlist', WishlistViewSet, basename='wishlist')

urlpatterns = [
    path('login/', LoginView.as_view(), name='login'),
    path('verify/', VerifyOTPView.as_view(), name='verify'),
    path('admin-login/', AdminLoginView.as_view(), name='admin-login'),
    path('google-login/', GoogleAdminLoginView.as_view(), name='google-admin-login'),
    path('google-register/', GoogleAuthRegisterView.as_view(), name='google-auth-register'),
    path('delete-account-request/', DeleteAccountRequestView.as_view(), name='delete-account-request'),
    path('setup-status/', SetupStatusView.as_view(), name='setup-status'),
    path('workspace/<slug:slug>/', WorkspaceBrandingView.as_view(), name='workspace-branding'),
    path('bootstrap-superadmin/', BootstrapSuperAdminView.as_view(), name='bootstrap-superadmin'),
    path('accept-terms/', AcceptTermsView.as_view(), name='accept-terms'),
    path('token/refresh/', StoreAwareTokenRefreshView.as_view(), name='token-refresh'),
    path('switch-store/', SwitchStoreView.as_view(), name='switch-store'),
    path('me/', CurrentUserView.as_view(), name='auth-me'),
    path('profile/', SelfProfileUpdateView.as_view(), name='auth-profile-update'),
    path('change-password/', ChangePasswordView.as_view(), name='auth-change-password'),
    path('logout-all/', LogoutAllSessionsView.as_view(), name='auth-logout-all'),
    path('forgot-password/request/', ForgotPasswordRequestView.as_view(), name='auth-forgot-password-request'),
    path('forgot-password/confirm/', ForgotPasswordConfirmView.as_view(), name='auth-forgot-password-confirm'),
    path('wallet/', CustomerWalletView.as_view(), name='customer-wallet'),
    path('wallet/topup/initiate/', WalletTopupInitiateView.as_view(), name='customer-wallet-topup-initiate'),
    path('wallet/topup/verify/', WalletTopupVerifyView.as_view(), name='customer-wallet-topup-verify'),
    path('store-app/generate-pairing-otp/', GenerateStorePairingOTPView.as_view(), name='store-app-generate-pairing-otp'),
    path('store-app/pair-login/', StoreAppPairLoginView.as_view(), name='store-app-pair-login'),
    path('store-app/pair-device/', PairDeviceAuthenticatedView.as_view(), name='store-app-pair-device'),
    path('store-app/reassign-device/', ReassignPairedDeviceView.as_view(), name='store-app-reassign-device'),
    path('store-app/paired-devices/', PairedDevicesListView.as_view(), name='store-app-paired-devices'),
    path('store-app/revoke-device/', RevokePairedDeviceView.as_view(), name='store-app-revoke-device'),
    path('store-app/counters/', StoreCountersView.as_view(), name='store-app-counters'),
    path('store-app/close-session/', CloseTerminalSessionView.as_view(), name='store-app-close-session'),
    path('', include(router.urls)),
]
