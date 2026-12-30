from django.urls import path
from saas.views import (
    MySubscriptionCreateCheckoutView,
    MySubscriptionManualPaymentView,
    MySubscriptionSelectPlanView,
    MySubscriptionStripeCheckoutView,
    MySubscriptionStripeVerifyView,
    MySubscriptionVerifyPaymentView,
    MySubscriptionView,
    PlatformInvoiceMarkPaidView,
    PlatformInvoiceRejectView,
    PlatformInvoicesView,
    PlatformNotificationDetailView,
    PlatformNotificationSyncView,
    PlatformNotificationsView,
    PlatformOverviewView,
    PlatformPlanDetailView,
    PlatformPlansView,
    PlatformPurgeQueueView,
    PlatformTenantDetailView,
    PlatformTenantsView,
    PlatformVerificationsView,
    PlatformVerifyPathView,
    PlatformWebsiteConfigView,
    GooglePlayBillingVerifyView,
    PublicAppVersionView,
    PublicPlansView,
    PublicSignupSendEmailOtpView,
    PublicSignupVerifyEmailOtpView,
    PublicSiteConfigView,
    PublicTenantSignupView,
    PublicTrialVerifyInitiateView,
    RazorpaySubscriptionWebhookView,
    StripeSubscriptionWebhookView,
    SubscriptionInvoiceReceiptView,
)
from saas.support_views import (
    PlatformSupportTicketDetailView,
    PlatformSupportTicketReplyView,
    PlatformSupportTicketsView,
    TenantSupportTicketCloseView,
    TenantSupportTicketDetailView,
    TenantSupportTicketReplyView,
    TenantSupportTicketsView,
)

urlpatterns = [
    # Public App Versioning (Windows / Linux / Android Store Apps)
    path('app/version/', PublicAppVersionView.as_view(), name='saas-app-version'),

    # Google Play Billing Verification (Android ExiDash Business App)
    path('billing/google-play/verify/', GooglePlayBillingVerifyView.as_view(), name='saas-google-play-verify'),

    # Public Dynamic Website & Signup
    path('site/', PublicSiteConfigView.as_view(), name='saas-public-site'),
    path('plans/', PublicPlansView.as_view(), name='saas-public-plans'),
    path('signup/send-email-otp/', PublicSignupSendEmailOtpView.as_view(), name='saas-signup-send-email-otp'),
    path('signup/verify-email-otp/', PublicSignupVerifyEmailOtpView.as_view(), name='saas-signup-verify-email-otp'),
    path('signup/', PublicTenantSignupView.as_view(), name='saas-public-signup'),
    path('signup/verify-init/', PublicTrialVerifyInitiateView.as_view(), name='saas-signup-verify-init'),

    # Tenant Billing, Plans & Multi-Gateway Payments
    path('my-subscription/', MySubscriptionView.as_view(), name='saas-my-subscription'),
    path('my-subscription/select-plan/', MySubscriptionSelectPlanView.as_view(), name='saas-select-plan'),
    path('my-subscription/create-checkout/', MySubscriptionCreateCheckoutView.as_view(), name='saas-create-checkout'),
    path('my-subscription/verify-payment/', MySubscriptionVerifyPaymentView.as_view(), name='saas-verify-payment'),
    path('my-subscription/stripe/create-checkout/', MySubscriptionStripeCheckoutView.as_view(), name='saas-stripe-create-checkout'),
    path('my-subscription/stripe/verify/', MySubscriptionStripeVerifyView.as_view(), name='saas-stripe-verify'),
    path('my-subscription/manual-payment/', MySubscriptionManualPaymentView.as_view(), name='saas-manual-payment'),
    path('my-subscription/invoices/<int:pk>/receipt/', SubscriptionInvoiceReceiptView.as_view(), name='saas-invoice-receipt'),

    # Payment Webhooks
    path('webhooks/razorpay/', RazorpaySubscriptionWebhookView.as_view(), name='saas-razorpay-webhook'),
    path('webhooks/stripe/', StripeSubscriptionWebhookView.as_view(), name='saas-stripe-webhook'),

    # Tenant Support Tickets (Owner & Staff)
    path('support/tickets/', TenantSupportTicketsView.as_view(), name='saas-support-tickets'),
    path('support/tickets/<int:pk>/', TenantSupportTicketDetailView.as_view(), name='saas-support-ticket-detail'),
    path('support/tickets/<int:pk>/reply/', TenantSupportTicketReplyView.as_view(), name='saas-support-ticket-reply'),
    path('support/tickets/<int:pk>/close/', TenantSupportTicketCloseView.as_view(), name='saas-support-ticket-close'),

    # Platform Owner Console (secret path + standalone is_superuser with tenant=None)
    path('platform/verify-path/', PlatformVerifyPathView.as_view(), name='saas-platform-verify-path'),
    path('platform/overview/', PlatformOverviewView.as_view(), name='saas-platform-overview'),
    path('platform/notifications/', PlatformNotificationsView.as_view(), name='saas-platform-notifications'),
    path('platform/purge-queue/', PlatformPurgeQueueView.as_view(), name='saas-platform-purge-queue'),
    path('platform/notifications/sync/', PlatformNotificationSyncView.as_view(), name='saas-platform-notifications-sync'),
    path('platform/notifications/<int:pk>/', PlatformNotificationDetailView.as_view(), name='saas-platform-notification-detail'),
    path('platform/website-config/', PlatformWebsiteConfigView.as_view(), name='saas-platform-website-config'),
    path('platform/tenants/', PlatformTenantsView.as_view(), name='saas-platform-tenants'),
    path('platform/tenants/<int:pk>/', PlatformTenantDetailView.as_view(), name='saas-platform-tenant-detail'),
    path('platform/plans/', PlatformPlansView.as_view(), name='saas-platform-plans'),
    path('platform/plans/<int:pk>/', PlatformPlanDetailView.as_view(), name='saas-platform-plan-detail'),
    path('platform/invoices/', PlatformInvoicesView.as_view(), name='saas-platform-invoices'),
    path('platform/verifications/', PlatformVerificationsView.as_view(), name='saas-platform-verifications'),
    path('platform/invoices/<int:pk>/mark-paid/', PlatformInvoiceMarkPaidView.as_view(), name='saas-platform-invoice-paid'),
    path('platform/invoices/<int:pk>/approve/', PlatformInvoiceMarkPaidView.as_view(), name='saas-platform-invoice-approve'),
    path('platform/invoices/<int:pk>/reject/', PlatformInvoiceRejectView.as_view(), name='saas-platform-invoice-reject'),
    path('platform/invoices/<int:pk>/receipt/', SubscriptionInvoiceReceiptView.as_view(), name='saas-platform-invoice-receipt'),
    path('platform/support/tickets/', PlatformSupportTicketsView.as_view(), name='saas-platform-support-tickets'),
    path('platform/support/tickets/<int:pk>/', PlatformSupportTicketDetailView.as_view(), name='saas-platform-support-ticket-detail'),
    path('platform/support/tickets/<int:pk>/reply/', PlatformSupportTicketReplyView.as_view(), name='saas-platform-support-ticket-reply'),
]
