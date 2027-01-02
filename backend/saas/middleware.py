from django.http import JsonResponse
from django.utils import timezone

from core.utils.stores import is_global_admin, resolve_user_tenant_id
from saas.entitlements import get_tenant_subscription

ALLOWED_PREFIXES = (
    '/api/auth/admin-login/',
    '/api/auth/google-login/',
    '/api/auth/login/',
    '/api/auth/verify/',
    '/api/auth/me/',
    '/api/auth/token/',
    '/api/auth/register/',
    '/api/auth/forgot-password/',
    '/api/auth/reset-password/',
    '/api/auth/change-password/',
    '/api/auth/logout/',
    '/api/auth/logout-all/',
    '/api/auth/accept-terms/',
    '/api/auth/workspace/',
    '/api/admin/token/refresh/',
    '/api/admin/backups/status/',
    '/api/admin/backups/download/',
    '/api/health/',
    '/api/core/health/',
    '/api/saas/site/',
    '/api/saas/plans/',
    '/api/saas/app/version/',
    '/api/saas/signup/',
    '/api/saas/my-subscription/',
    '/api/saas/billing/google-play/verify/',
    '/api/saas/support/',
    '/api/saas/webhooks/',
    '/api/vendors/partner-portal/',
    '/api/vendors/commission-slabs/',
)

# Strictly ONLINE (Dark Store / Delivery App) API prefixes
ONLINE_ONLY_PREFIXES = (
    '/api/delivery/',
    '/api/admin/delivery-zones/',
    '/api/admin/riders/',
    '/api/admin/deliveries/',
    '/api/admin/banners/',
    '/api/admin/coupons/',
    '/api/admin/wallets/',
    '/api/orders/picktasks/',
    '/api/orders/packages/',
    '/api/orders/coupons/',
)

# Strictly OFFLINE (Super Store / Walk-in POS) API prefixes
OFFLINE_POS_ONLY_PREFIXES = (
    '/api/pos/',
    '/api/admin/pos-shifts/',
    '/api/admin/pos-discount-tiers/',
    '/api/admin/pos-loyalty-milestones/',
    '/api/admin/pos-loyalty-redemptions/',
    '/api/orders/pos_customers/',
    '/api/orders/pos_checkout/',
    '/api/orders/pos_remote_scan/',
    '/api/orders/pos_display_sync/',
    '/api/orders/terminals/',
    '/api/orders/customer_returns/',
    '/api/auth/store-app/',
)

# Strictly MULTI-BRANCH / MEGA HUB prefixes
HQ_PANEL_PREFIXES = (
    '/api/admin/hq/',
)

MEGA_HUB_ONLY_PREFIXES = (
    '/api/inventory/procurement/outbound-transfer/',
    '/api/inventory/procurement/receive-box/',
)


class TenantSubscriptionMiddleware:
    """
    Unbypassable API enforcement for SaaS tenant subscriptions & plan entitlements:
    - Platform Owners (is_superuser / global CEO) are never blocked.
    - Auth, billing checkout, plans, health, webhooks, and support tickets remain accessible
      so locked owners can always renew or contact ExiDash Support.
    - Enforces 402 SUBSCRIPTION_LOCKED on expired/suspended workspaces (LIFETIME never expires).
    - Enforces 403 FEATURE_NOT_IN_PLAN for BOTH subscription AND LIFETIME workspaces so:
        * Offline-only plans cannot access Online Delivery APIs
        * Online-only plans cannot access Offline POS APIs
        * Single-store plans cannot access HQ Admin Panel or Mega Hub transfer APIs
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path or ''
        if path.startswith('/api/') and not any(path.startswith(p) for p in ALLOWED_PREFIXES):
            user = getattr(request, 'user', None)
            if not (user and user.is_authenticated):
                auth_header = request.META.get('HTTP_AUTHORIZATION') or ''
                if auth_header.startswith('Bearer '):
                    try:
                        from rest_framework_simplejwt.authentication import JWTAuthentication
                        jwt_auth = JWTAuthentication()
                        validated = jwt_auth.get_validated_token(auth_header.split(' ', 1)[1].strip())
                        user = jwt_auth.get_user(validated)
                    except Exception:
                        user = None

            user_role = str(getattr(user, 'role', '') or '').upper()
            is_tenant_actor = bool(getattr(user, 'is_internal_staff', False) or user_role in ('PARTNER', 'RIDER'))
            if (
                user
                and getattr(user, 'is_authenticated', False)
                and not is_global_admin(user)
                and is_tenant_actor
            ):
                tid = resolve_user_tenant_id(user)
                if tid:
                    sub = get_tenant_subscription(tid, auto_create=False)
                    if not sub:
                        return JsonResponse(
                            {
                                'error': 'No active FinovaPOS subscription found for your store. Please activate a plan in Settings → Plan & billing.',
                                'code': 'SUBSCRIPTION_LOCKED',
                                'reason': 'NO_SUBSCRIPTION',
                            },
                            status=402,
                        )
                    now = timezone.now()
                    if not sub.tenant.is_active or sub.status in ('SUSPENDED', 'PAST_DUE'):
                        return JsonResponse(
                            {
                                'error': 'Your FinovaPOS workspace is suspended or past due. Please renew in Settings → Plan & billing or contact Support.',
                                'code': 'SUBSCRIPTION_LOCKED',
                                'reason': sub.status if sub.status in ('SUSPENDED', 'PAST_DUE') else 'SUSPENDED',
                            },
                            status=402,
                        )

                    is_lifetime = bool(sub.status == 'LIFETIME' or sub.billing_cycle == 'LIFETIME' or getattr(sub.plan, 'is_lifetime', False))
                    if not is_lifetime:
                        end_dt = sub.trial_ends_at if (sub.status == 'TRIAL' and sub.trial_ends_at) else sub.current_period_end
                        if end_dt and end_dt < now:
                            if not sub.paused_at:
                                sub.paused_at = now
                                sub.save(update_fields=['paused_at', 'updated_at'])
                            return JsonResponse(
                                {
                                    'error': 'Your trial or subscription plan has expired. Please pay in Settings → Plan & billing to unlock immediately.',
                                    'code': 'SUBSCRIPTION_LOCKED',
                                    'reason': 'EXPIRED',
                                },
                                status=402,
                            )

                    # Strict channel & multi-branch entitlement checks
                    plan = sub.plan
                    if any(path.startswith(p) for p in ONLINE_ONLY_PREFIXES) and not plan.allow_online:
                        return JsonResponse(
                            {
                                'error': f'Commerce & Delivery features (Fulfillment Centers, Zones, Riders, Storefront Orders) are not included in your "{plan.name}" plan.',
                                'code': 'FEATURE_NOT_IN_PLAN',
                                'required': 'ONLINE',
                            },
                            status=403,
                        )
                    if any(path.startswith(p) for p in OFFLINE_POS_ONLY_PREFIXES) and not plan.allow_pos:
                        return JsonResponse(
                            {
                                'error': f'Point of Sale features (In-Store Billing, Shifts, Credit Accounts, Loyalty) are not included in your "{plan.name}" plan.',
                                'code': 'FEATURE_NOT_IN_PLAN',
                                'required': 'OFFLINE_POS',
                            },
                            status=403,
                        )
                    if any(path.startswith(p) for p in HQ_PANEL_PREFIXES) and not (plan.allow_hq_panel or plan.max_mega_stores != 0):
                        return JsonResponse(
                            {
                                'error': f'The HQ Console (3-Tier) is not included in your "{plan.name}" single-location plan. Upgrade to a Multi-Location plan.',
                                'code': 'FEATURE_NOT_IN_PLAN',
                                'required': 'MULTI_BRANCH',
                            },
                            status=403,
                        )
                    if any(path.startswith(p) for p in MEGA_HUB_ONLY_PREFIXES) and not (plan.allow_mega_hub or plan.max_mega_stores != 0):
                        return JsonResponse(
                            {
                                'error': f'Central Hub transfers are not included in your "{plan.name}" single-location plan. Upgrade to a Multi-Location plan.',
                                'code': 'FEATURE_NOT_IN_PLAN',
                                'required': 'MULTI_BRANCH',
                            },
                            status=403,
                        )

        return self.get_response(request)
