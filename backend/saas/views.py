from datetime import timedelta
from decimal import Decimal
import json
import uuid

from django.conf import settings as django_settings
from django.db import transaction
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.utils import timezone
from django.utils.html import escape
from django.utils.text import slugify
from rest_framework import permissions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsManagerOrAdmin
from core.utils.audit import record_audit_log
from core.utils.security import get_trusted_client_ip
from core.utils.stores import is_global_admin, resolve_user_tenant_id
from saas.entitlements import (
    compute_subscription_timing,
    ensure_default_plans,
    get_plan_price_for_currency,
    get_tenant_subscription,
    get_tenant_usage,
)
from saas.models import (
    PlatformNotification,
    PlatformWebsiteConfig,
    SubscriptionPlan,
    TenantInvoice,
    TenantSubscription,
)
from saas.notifications import (
    create_platform_event_notification,
    sync_subscription_expiry_notifications,
)
from saas.payment_gateways import (
    activate_invoice_payment,
    create_razorpay_order,
    create_stripe_checkout_session,
    generate_invoice_number,
    get_gateway_availability,
    retrieve_stripe_session,
    verify_razorpay_signature,
    verify_razorpay_webhook_signature,
    verify_stripe_webhook_signature,
)
from users.models import User
from warehouse.models import Store, Tenant


class IsPlatformOwner(permissions.BasePermission):
    """Strictly standalone ExiDash company platform owner (is_superuser and tenant_id is None)."""
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.is_superuser
            and getattr(request.user, 'tenant_id', None) is None
        )


class PlatformVerifyPathView(APIView):
    """Verify the secret Company Console slug in constant time without revealing it."""
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        import hmac
        expected = (getattr(django_settings, 'PLATFORM_CONSOLE_PATH', '') or '').strip().strip('/')
        provided = str(request.data.get('slug') or '').strip().strip('/')
        if not expected or not provided or not hmac.compare_digest(provided, expected):
            return Response({'error': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'ok': True})


def _resolve_request_tenant_id(request):
    tid = resolve_user_tenant_id(request.user)
    if not tid and is_global_admin(request.user):
        default_t = Tenant.objects.filter(slug='default').first() or Tenant.objects.first()
        tid = default_t.id if default_t else None
    return tid


def _is_tenant_owner_user(user):
    return bool(getattr(user, 'role', '') in ('ADMIN', 'CEO') or getattr(user, 'is_superuser', False))


def _site_base_url() -> str:
    return (getattr(django_settings, 'SITE_URL', '') or 'https://exidash.feroxtimes.com').strip().rstrip('/')


def _resolve_business_profile(raw_type: str) -> str:
    t = str(raw_type or '').strip().lower()
    if any(k in t for k in ('super', 'hyper', 'mart')):
        return 'SUPERMARKET'
    if any(k in t for k in ('cloth', 'apparel', 'fashion', 'garment', 'boutique')):
        return 'CLOTHING_APPAREL'
    if any(k in t for k in ('pharm', 'medic', 'chemist', 'drug')):
        return 'PHARMACY'
    if any(k in t for k in ('electr', 'mobile', 'gadget', 'hardware', 'appliance')):
        return 'ELECTRONICS'
    return 'GENERAL_GROCERY'


def _derive_store_short_code(name: str) -> str:
    words = [''.join(c for c in w if c.isalnum()) for w in str(name or '').upper().split()]
    words = [w for w in words if w]
    if len(words) >= 2:
        code = ''.join(w[0] for w in words[:4])[:6]
    elif len(words) == 1:
        code = words[0][:4]
    else:
        code = 'STR'
    return code or 'STR'


def _provision_default_single_store(tenant, owner=None, *, business_type='', address='', phone='', email='', gstin=''):
    """Auto-create the single SUPER_STORE + default Counter 1 (POS-001) and link the owner."""
    from orders.views.terminals import ensure_default_terminal

    store = Store.objects.filter(tenant=tenant).order_by('id').first()
    if not store:
        short_code = _derive_store_short_code(tenant.name)
        store = Store.objects.create(
            tenant=tenant,
            name=(tenant.name or 'Main Store')[:120],
            pos_display_name=(tenant.name or 'Main Store')[:150],
            short_code=short_code,
            invoice_prefix=short_code,
            address=(address or 'Main Store')[:500],
            store_type='SUPER_STORE',
            is_active=True,
            gstin=(str(gstin or '').strip().upper()[:20] or None),
            support_phone=str(phone or '').strip()[:30],
            support_email=(str(email or '').strip().lower() or None),
            business_profile=_resolve_business_profile(business_type),
            bin_tracking_enabled=False,
            partner_portal_enabled=False,
            pos_loyalty_enabled=True,
            terminal_config={
                'paper_width': '80mm',
                'auto_print': True,
                'require_customer_phone': False,
                'pos_cheque': True,
                'pay_later_credit': True,
                'consignment_partners': False,
                'counters': ['Counter 1'],
            },
        )

    ensure_default_terminal(store)

    from vendors.models import Vendor
    if not Vendor.objects.filter(tenant=tenant, name__iexact='Self').exists():
        Vendor.objects.create(
            tenant=tenant,
            name='Self',
            contact_person='Store Owner',
            phone=str(phone or '0000000000').strip()[:20] or '0000000000',
            vendor_type='WHOLESALER_STOCKIST',
            credit_period_days=0,
            default_commission_percentage=Decimal('0.00'),
            is_active=True,
        )

    if owner and getattr(owner, 'store_id', None) != store.id:
        owner.store = store
        owner.save(update_fields=['store'])

    if not tenant.onboarding_completed:
        tenant.onboarding_completed = True
        tenant.save(update_fields=['onboarding_completed'])

    return store


class SubscriptionPlanSerializer(serializers.ModelSerializer):
    subscribers_count = serializers.SerializerMethodField()

    class Meta:
        model = SubscriptionPlan
        fields = [
            'id', 'code', 'name', 'tagline', 'description',
            'badge_text', 'is_featured', 'is_lifetime', 'features_list',
            'price_monthly', 'price_yearly', 'price_onetime',
            'price_monthly_usd', 'price_yearly_usd', 'price_onetime_usd',
            'trial_days',
            'max_super_stores', 'max_dark_stores', 'max_mega_stores', 'max_counters', 'max_staff',
            'allow_pos', 'allow_online', 'allow_mega_hub',
            'allow_multi_branch', 'allow_hq_panel',
            'allow_whatsapp_api', 'allow_loyalty', 'allow_gs1_api',
            'is_active', 'is_public', 'sort_order', 'subscribers_count',
        ]

    def get_subscribers_count(self, obj):
        return obj.subscriptions.count()


class TenantInvoiceSerializer(serializers.ModelSerializer):
    tenant_name = serializers.CharField(source='tenant.name', read_only=True)
    plan_name = serializers.SerializerMethodField()
    plan_code = serializers.SerializerMethodField()
    gateway_label = serializers.CharField(source='get_gateway_display', read_only=True)

    class Meta:
        model = TenantInvoice
        fields = [
            'id', 'tenant', 'tenant_name', 'subscription', 'plan', 'plan_code', 'plan_name',
            'billing_cycle', 'gateway', 'gateway_label',
            'gateway_order_id', 'gateway_payment_id',
            'invoice_number', 'amount', 'currency', 'status',
            'period_start', 'period_end', 'paid_at', 'payment_ref',
            'payment_proof_ref', 'payment_proof_notes', 'rejected_reason',
            'notes', 'created_at',
        ]
        read_only_fields = ('invoice_number', 'created_at')

    def get_plan_name(self, obj):
        if obj.plan:
            return obj.plan.name
        if obj.subscription and obj.subscription.plan:
            return obj.subscription.plan.name
        return ''

    def get_plan_code(self, obj):
        if obj.plan:
            return obj.plan.code
        if obj.subscription and obj.subscription.plan:
            return obj.subscription.plan.code
        return ''


class PlatformNotificationSerializer(serializers.ModelSerializer):
    tenant_name = serializers.CharField(source='tenant.name', read_only=True, default='')
    tenant_slug = serializers.CharField(source='tenant.slug', read_only=True, default='')
    plan_name = serializers.CharField(source='subscription.plan.name', read_only=True, default='')
    sub_status = serializers.CharField(source='subscription.status', read_only=True, default='')
    type_label = serializers.CharField(source='get_notif_type_display', read_only=True)

    class Meta:
        model = PlatformNotification
        fields = [
            'id', 'tenant', 'tenant_name', 'tenant_slug',
            'subscription', 'plan_name', 'sub_status',
            'notif_type', 'type_label', 'severity', 'title', 'message',
            'contact_name', 'contact_phone', 'contact_email',
            'days_left_snapshot', 'status', 'call_notes',
            'contacted_at', 'email_sent', 'created_at', 'updated_at',
        ]


class PlatformWebsiteConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlatformWebsiteConfig
        fields = [
            'brand_name', 'brand_tagline',
            'announcement_enabled', 'announcement_text',
            'hero_title', 'hero_subtitle',
            'hero_cta_primary', 'hero_cta_secondary',
            'default_trial_days', 'trial_verification_fee_inr',
            'desktop_app_version',
            'download_windows_url', 'download_linux_url', 'download_linux_deb_url',
            'download_android_admin_url', 'download_android_store_url',
            'download_android_customer_url', 'download_android_rider_url',
            'sales_phone', 'sales_whatsapp', 'sales_email', 'support_hours',
            'setup_guide_url', 'onboarding_config',
            'company_legal_name', 'company_address', 'company_gstin',
            'company_upi_id', 'bank_name', 'bank_account_name',
            'bank_account_number', 'bank_ifsc', 'payment_instructions',
            'modules', 'faqs', 'updated_at',
        ]
        read_only_fields = ('updated_at',)


def _public_gateway_summary():
    """Safe public representation of payment gateways (no private bank account number on public landing)."""
    gw = get_gateway_availability()
    return {
        'razorpay_enabled': gw['razorpay']['enabled'],
        'stripe_enabled': gw['stripe']['enabled'],
        'manual_transfer_enabled': True,
        'upi_enabled': gw['manual_transfer']['upi_configured'],
        'bank_enabled': gw['manual_transfer']['bank_configured'],
        'currencies': ['INR', 'USD'],
    }


def _safe_sync_notifications():
    """Throttled notification scan (runs at most once per 2 min per request cycle via Redis)."""
    from django.core.cache import cache
    lock_key = 'saas_notif_sync_lock_v1'
    try:
        if cache.get(lock_key):
            return 0
        cache.set(lock_key, '1', timeout=120)
    except Exception:
        pass
    try:
        return sync_subscription_expiry_notifications(send_email=True)
    except Exception:
        return 0


class PublicSiteConfigView(APIView):
    """Dynamic website config + live public plans + enabled payment methods (no secrets)."""
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        ensure_default_plans()
        cfg = PlatformWebsiteConfig.get_solo()
        plans = SubscriptionPlan.objects.filter(is_active=True, is_public=True).order_by('sort_order', 'price_monthly', 'id')
        brand_out = 'FinovaPOS' if str(cfg.brand_name or '').strip().lower() in ('', 'exidash', 'exidash store pos') else cfg.brand_name
        legal_out = 'FinovaPOS' if str(cfg.company_legal_name or '').strip().lower() in ('', 'exidash', 'exidash store pos') else (cfg.company_legal_name or brand_out)
        return Response({
            'site': {
                'brand_name': brand_out,
                'brand_tagline': cfg.brand_tagline,
                'announcement_enabled': cfg.announcement_enabled,
                'announcement_text': cfg.announcement_text,
                'hero_title': cfg.hero_title,
                'hero_subtitle': cfg.hero_subtitle,
                'hero_cta_primary': cfg.hero_cta_primary,
                'hero_cta_secondary': cfg.hero_cta_secondary,
                'default_trial_days': int(cfg.default_trial_days or 30),
                'trial_verification_fee_inr': 0,
                'desktop_app_version': cfg.desktop_app_version or '1.0.0',
                'downloads': {
                    'windows_exe': cfg.download_windows_url or '',
                    'linux_appimage': cfg.download_linux_url or '',
                    'linux_deb': cfg.download_linux_deb_url or '',
                    'android_store': cfg.download_android_store_url or '',
                },
                'sales_phone': cfg.sales_phone,
                'sales_whatsapp': cfg.sales_whatsapp,
                'sales_email': cfg.sales_email,
                'support_hours': cfg.support_hours,
                'setup_guide_url': (cfg.setup_guide_url or '').strip() or f"{_site_base_url()}/setup-guide",
                'onboarding_config': cfg.onboarding_config if isinstance(cfg.onboarding_config, dict) else {},
                'company_legal_name': legal_out,
                'company_address': cfg.company_address or '',
                'company_gstin': cfg.company_gstin or '',
                'modules': cfg.modules if isinstance(cfg.modules, list) else [],
                'faqs': cfg.faqs if isinstance(cfg.faqs, list) else [],
            },
            'plans': SubscriptionPlanSerializer(plans, many=True).data,
            'payment_gateways': _public_gateway_summary(),
        })


class PublicPlansView(APIView):
    """Public list of active SaaS plans for onboarding & pricing picker."""
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        ensure_default_plans()
        plans = SubscriptionPlan.objects.filter(is_active=True, is_public=True).order_by('sort_order', 'price_monthly', 'id')
        return Response(SubscriptionPlanSerializer(plans, many=True).data)


class MySubscriptionView(APIView):
    """Current tenant's subscription, usage meters, available plans, gateways, and invoices."""
    permission_classes = [IsManagerOrAdmin]

    def get(self, request):
        tid = _resolve_request_tenant_id(request)
        if not tid:
            return Response({'error': 'No tenant workspace found for your account.'}, status=status.HTTP_404_NOT_FOUND)

        sub = get_tenant_subscription(tid, auto_create=True)
        timing = compute_subscription_timing(sub)
        usage = get_tenant_usage(tid)
        invoices = TenantInvoice.objects.select_related('plan', 'subscription__plan').filter(tenant_id=tid).order_by('-created_at', '-id')[:40]
        plans = SubscriptionPlan.objects.filter(is_active=True, is_public=True).order_by('sort_order', 'price_monthly', 'id')
        cfg = PlatformWebsiteConfig.get_solo()
        gw = get_gateway_availability()

        site_base = (getattr(django_settings, 'SITE_URL', '') or '').strip().rstrip('/')
        billing_portal_url = f'{site_base}/billing?tenant={sub.tenant.slug}' if site_base else ''

        return Response({
            'billing_portal_url': billing_portal_url,
            'tenant': {
                'id': sub.tenant.id,
                'name': sub.tenant.name,
                'slug': sub.tenant.slug,
                'is_active': sub.tenant.is_active,
            },
            'subscription': {
                'id': sub.id,
                'status': sub.status,
                'billing_cycle': sub.billing_cycle,
                'preferred_currency': sub.preferred_currency or 'INR',
                'is_lifetime': timing.get('is_lifetime', False),
                'started_at': sub.started_at,
                'trial_ends_at': sub.trial_ends_at,
                'current_period_end': sub.current_period_end,
                'days_left': timing['days_left'],
                'is_expired': timing['is_expired'],
                'is_suspended': timing['is_suspended'],
                'is_locked': timing['is_locked'],
                'is_expiring_soon': timing['is_expiring_soon'],
                'plan': SubscriptionPlanSerializer(sub.plan).data,
            },
            'usage': usage,
            'invoices': TenantInvoiceSerializer(invoices, many=True).data,
            'available_plans': SubscriptionPlanSerializer(plans, many=True).data,
            'payment_gateways': {
                'razorpay': {
                    'enabled': gw['razorpay']['enabled'],
                    'mode': gw['razorpay']['mode'],
                    'currencies': gw['razorpay']['currencies'],
                    'methods': gw['razorpay']['methods'],
                },
                'stripe': {
                    'enabled': gw['stripe']['enabled'],
                    'mode': gw['stripe']['mode'],
                    'currencies': gw['stripe']['currencies'],
                    'methods': gw['stripe']['methods'],
                },
                'manual_transfer': gw['manual_transfer'],
            },
            'sales_contact': {
                'phone': cfg.sales_phone,
                'whatsapp': cfg.sales_whatsapp,
                'email': cfg.sales_email,
                'support_hours': cfg.support_hours,
            },
        })


class MySubscriptionSelectPlanView(APIView):
    """Self-serve trial downgrade/switch only (upgrades & paid renewals require payment)."""
    permission_classes = [IsManagerOrAdmin]

    def post(self, request):
        if not _is_tenant_owner_user(request.user):
            return Response({'error': 'Only Tenant Admins or CEOs can change the subscription plan.'}, status=status.HTTP_403_FORBIDDEN)

        tid = _resolve_request_tenant_id(request)
        if not tid:
            return Response({'error': 'No tenant workspace found.'}, status=status.HTTP_404_NOT_FOUND)

        plan_code = str(request.data.get('plan_code') or '').strip().upper()
        billing_cycle = str(request.data.get('billing_cycle') or 'MONTHLY').upper()
        if billing_cycle not in ('MONTHLY', 'YEARLY'):
            billing_cycle = 'MONTHLY'

        ensure_default_plans()
        plan = SubscriptionPlan.objects.filter(code__iexact=plan_code, is_active=True).first()
        if not plan:
            return Response({'error': 'Invalid subscription plan selected.'}, status=status.HTTP_400_BAD_REQUEST)

        sub = get_tenant_subscription(tid, auto_create=True)
        timing = compute_subscription_timing(sub)

        # Strictly block free upgrades, suspended switches, expired switches, or paid cycle swaps
        if not is_global_admin(request.user):
            if sub.status in ('SUSPENDED', 'PAST_DUE') or timing['is_locked']:
                return Response(
                    {
                        'error': 'Your subscription is expired or suspended. Please complete payment to activate a plan.',
                        'code': 'PAYMENT_REQUIRED',
                    },
                    status=status.HTTP_402_PAYMENT_REQUIRED,
                )
            cur = sub.plan
            if sub.status == 'ACTIVE' and (plan.code != cur.code or billing_cycle != sub.billing_cycle):
                return Response(
                    {
                        'error': 'To change or renew an active paid plan, please complete checkout or contact Support.',
                        'code': 'PAYMENT_REQUIRED',
                    },
                    status=status.HTTP_402_PAYMENT_REQUIRED,
                )
            is_paid_upgrade = (
                Decimal(str(plan.price_monthly)) > Decimal(str(cur.price_monthly))
                or (cur.max_super_stores == 0 and plan.max_super_stores != 0)
                or (cur.max_dark_stores == 0 and plan.max_dark_stores != 0)
                or (cur.max_mega_stores == 0 and plan.max_mega_stores != 0)
            )
            if is_paid_upgrade and plan.code != cur.code:
                return Response(
                    {
                        'error': f'Upgrading to "{plan.name}" requires payment. Click Pay / Upgrade to complete checkout.',
                        'code': 'PAYMENT_REQUIRED',
                    },
                    status=status.HTTP_402_PAYMENT_REQUIRED,
                )

        # Prevent downgrading below current active facility, counter, or staff counts
        usage = get_tenant_usage(tid)
        if plan.max_super_stores == 0 and usage['super_stores'] > 0:
            return Response({'error': f'Cannot switch to {plan.name}: you have {usage["super_stores"]} active Super Store(s).'}, status=status.HTTP_400_BAD_REQUEST)
        if plan.max_dark_stores == 0 and usage['dark_stores'] > 0:
            return Response({'error': f'Cannot switch to {plan.name}: you have {usage["dark_stores"]} active Dark Store(s).'}, status=status.HTTP_400_BAD_REQUEST)
        if plan.max_mega_stores == 0 and usage['mega_stores'] > 0:
            return Response({'error': f'Cannot switch to {plan.name}: you have {usage["mega_stores"]} active Mega Store Hub(s).'}, status=status.HTTP_400_BAD_REQUEST)
        max_counters = int(getattr(plan, 'max_counters', 0) or 0)
        if max_counters > 0 and usage.get('active_counters', 0) > max_counters:
            return Response({'error': f'Cannot switch to {plan.name}: you have {usage["active_counters"]} active counter(s), limit is {max_counters}.'}, status=status.HTTP_400_BAD_REQUEST)
        if plan.max_staff and plan.max_staff > 0 and usage.get('active_staff', 0) > plan.max_staff:
            return Response({'error': f'Cannot switch to {plan.name}: you have {usage["active_staff"]} active staff member(s), limit is {plan.max_staff}.'}, status=status.HTTP_400_BAD_REQUEST)

        old_plan_code = sub.plan.code
        sub.plan = plan
        sub.billing_cycle = billing_cycle
        sub.save(update_fields=['plan', 'billing_cycle', 'updated_at'])

        sub.tenant.license_plan = plan.code
        sub.tenant.save(update_fields=['license_plan', 'updated_at'])

        record_audit_log(
            action='SETTINGS_UPDATE',
            summary=f'Changed SaaS plan from {old_plan_code} to {plan.code} ({billing_cycle})',
            request=request,
            store=getattr(request.user, 'store', None),
            target_model='TenantSubscription',
            target_id=str(sub.id),
            changes={'old_plan': old_plan_code, 'new_plan': plan.code, 'billing_cycle': billing_cycle},
        )
        return Response({
            'detail': f'Plan switched to {plan.name}.',
            'subscription': {
                'id': sub.id,
                'status': sub.status,
                'billing_cycle': sub.billing_cycle,
                'plan': SubscriptionPlanSerializer(plan).data,
            },
            'usage': usage,
        })


class MySubscriptionCreateCheckoutView(APIView):
    """Create a Razorpay INR order for SaaS plan payment (UPI / Cards / Netbanking / Wallets)."""
    permission_classes = [IsManagerOrAdmin]

    def post(self, request):
        if not _is_tenant_owner_user(request.user):
            return Response({'error': 'Only Tenant Admins or CEOs can pay for a subscription.'}, status=status.HTTP_403_FORBIDDEN)

        gw = get_gateway_availability()
        if not gw['razorpay']['enabled']:
            return Response(
                {'error': 'Razorpay checkout is currently unavailable. Please use Bank / UPI Transfer or Stripe, or contact Support.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        tid = _resolve_request_tenant_id(request)
        if not tid:
            return Response({'error': 'No tenant workspace found.'}, status=status.HTTP_404_NOT_FOUND)

        plan_code = str(request.data.get('plan_code') or '').strip().upper()
        billing_cycle = str(request.data.get('billing_cycle') or 'MONTHLY').strip().upper()
        if billing_cycle not in ('MONTHLY', 'YEARLY'):
            billing_cycle = 'MONTHLY'

        ensure_default_plans()
        plan = SubscriptionPlan.objects.filter(code__iexact=plan_code, is_active=True).first()
        if not plan:
            return Response({'error': 'Invalid subscription plan selected.'}, status=status.HTTP_400_BAD_REQUEST)

        amount, currency = get_plan_price_for_currency(plan, billing_cycle, 'INR')
        if amount <= Decimal('0.00'):
            return Response({'error': 'Selected plan has zero payable amount.'}, status=status.HTTP_400_BAD_REQUEST)

        sub = get_tenant_subscription(tid, auto_create=True)
        today = timezone.localdate()
        period_end = today + timedelta(days=365 if billing_cycle == 'YEARLY' else 30)
        inv = TenantInvoice.objects.create(
            tenant=sub.tenant,
            subscription=sub,
            plan=plan,
            billing_cycle=billing_cycle,
            gateway='RAZORPAY',
            invoice_number=generate_invoice_number('EXI-RZP'),
            amount=amount,
            currency='INR',
            status='PENDING',
            period_start=today,
            period_end=period_end,
            notes=f'Razorpay checkout for {plan.name} ({billing_cycle})',
        )
        try:
            ck = create_razorpay_order(inv, sub.tenant, request.user)
        except Exception as exc:
            inv.status = 'VOID'
            inv.rejected_reason = str(exc)[:220]
            inv.save(update_fields=['status', 'rejected_reason'])
            return Response({'error': f'Payment gateway error: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)

        inv.gateway_order_id = ck['order_id']
        inv.payment_ref = ck['order_id']
        inv.save(update_fields=['gateway_order_id', 'payment_ref'])

        return Response({
            **ck,
            'invoice_id': inv.id,
            'invoice_number': inv.invoice_number,
            'plan_code': plan.code,
            'plan_name': plan.name,
            'billing_cycle': billing_cycle,
        })


class MySubscriptionVerifyPaymentView(APIView):
    """
    Verify HMAC-SHA256 Razorpay payment signature and activate ONLY the server-stored
    invoice.plan & invoice.billing_cycle (prevents client plan-tampering!).
    """
    permission_classes = [IsManagerOrAdmin]

    def post(self, request):
        tid = _resolve_request_tenant_id(request)
        order_id = str(request.data.get('razorpay_order_id') or '').strip()
        payment_id = str(request.data.get('razorpay_payment_id') or '').strip()
        signature = str(request.data.get('razorpay_signature') or '').strip()

        if not order_id or not payment_id or not signature:
            return Response({'error': 'Missing payment verification fields.'}, status=status.HTTP_400_BAD_REQUEST)

        if not verify_razorpay_signature(order_id, payment_id, signature):
            return Response({'error': 'Invalid payment signature. Verification failed.'}, status=status.HTTP_400_BAD_REQUEST)

        inv = TenantInvoice.objects.select_related('tenant', 'subscription', 'plan').filter(
            tenant_id=tid,
            gateway='RAZORPAY',
        ).filter(
            Q(gateway_order_id=order_id) | Q(payment_ref=order_id)
        ).first()
        if not inv:
            return Response({'error': 'Matching Razorpay invoice not found for your workspace.'}, status=status.HTTP_404_NOT_FOUND)

        if inv.status == 'VOID':
            return Response({'error': 'This invoice has been voided and cannot be activated.'}, status=status.HTTP_400_BAD_REQUEST)

        # Verify authoritative payment amount, currency & status with Razorpay API when available
        try:
            from saas.payment_gateways import fetch_razorpay_payment
            rzp_pay = fetch_razorpay_payment(payment_id)
            if isinstance(rzp_pay, dict):
                pay_status = str(rzp_pay.get('status') or '').lower()
                pay_currency = str(rzp_pay.get('currency') or '').upper()
                pay_amount_paise = int(rzp_pay.get('amount') or 0)
                expected_paise = int((Decimal(str(inv.amount)) * 100).quantize(Decimal('1')))
                if pay_status not in ('captured', 'authorized'):
                    return Response({'error': f'Payment is not captured (status: {pay_status or "unknown"}).'}, status=status.HTTP_400_BAD_REQUEST)
                if pay_currency and pay_currency != str(inv.currency or 'INR').upper():
                    return Response({'error': 'Payment currency mismatch.'}, status=status.HTTP_400_BAD_REQUEST)
                if pay_amount_paise and abs(pay_amount_paise - expected_paise) > 1:
                    return Response({'error': 'Payment amount does not match invoice total.'}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:
            pass

        inv, activated = activate_invoice_payment(
            inv.id,
            payment_ref=payment_id,
            gateway_payment_id=payment_id,
            source_note=f'Verified Razorpay payment ({payment_id})',
        )
        if not activated:
            return Response({'status': 'already_paid', 'invoice_number': inv.invoice_number})

        record_audit_log(
            action='SETTINGS_UPDATE',
            summary=f'Paid SaaS invoice {inv.invoice_number} via Razorpay ({payment_id})',
            request=request,
            target_model='TenantInvoice',
            target_id=str(inv.id),
        )
        sub = get_tenant_subscription(tid, auto_create=True)
        return Response({
            'success': True,
            'message': f'{sub.plan.name} ({sub.billing_cycle}) is now active.',
            'invoice_number': inv.invoice_number,
            'status': sub.status,
            'plan_code': sub.plan.code,
            'current_period_end': sub.current_period_end.isoformat() if sub.current_period_end else None,
        })


class MySubscriptionStripeCheckoutView(APIView):
    """Create a Stripe Checkout Session for International & Domestic Cards (INR or USD)."""
    permission_classes = [IsManagerOrAdmin]

    def post(self, request):
        if not _is_tenant_owner_user(request.user):
            return Response({'error': 'Only Tenant Admins or CEOs can pay for a subscription.'}, status=status.HTTP_403_FORBIDDEN)

        gw = get_gateway_availability()
        if not gw['stripe']['enabled']:
            return Response(
                {'error': 'Stripe checkout is currently unavailable. Please use Razorpay or Bank / UPI Transfer, or contact Support.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        tid = _resolve_request_tenant_id(request)
        if not tid:
            return Response({'error': 'No tenant workspace found.'}, status=status.HTTP_404_NOT_FOUND)

        plan_code = str(request.data.get('plan_code') or '').strip().upper()
        billing_cycle = str(request.data.get('billing_cycle') or 'MONTHLY').strip().upper()
        currency = str(request.data.get('currency') or 'USD').strip().upper()
        if billing_cycle not in ('MONTHLY', 'YEARLY'):
            billing_cycle = 'MONTHLY'
        if currency not in ('INR', 'USD'):
            currency = 'USD'

        ensure_default_plans()
        plan = SubscriptionPlan.objects.filter(code__iexact=plan_code, is_active=True).first()
        if not plan:
            return Response({'error': 'Invalid subscription plan selected.'}, status=status.HTTP_400_BAD_REQUEST)

        amount, final_currency = get_plan_price_for_currency(plan, billing_cycle, currency)
        if amount <= Decimal('0.00'):
            return Response({'error': 'Selected plan has zero payable amount.'}, status=status.HTTP_400_BAD_REQUEST)

        sub = get_tenant_subscription(tid, auto_create=True)
        today = timezone.localdate()
        period_end = today + timedelta(days=365 if billing_cycle == 'YEARLY' else 30)
        site_url = _site_base_url()
        success_url = f'{site_url}/billing?tenant={sub.tenant.slug}&stripe_session_id={{CHECKOUT_SESSION_ID}}'
        cancel_url = f'{site_url}/billing?tenant={sub.tenant.slug}&stripe_cancelled=1'

        inv = TenantInvoice.objects.create(
            tenant=sub.tenant,
            subscription=sub,
            plan=plan,
            billing_cycle=billing_cycle,
            gateway='STRIPE',
            invoice_number=generate_invoice_number('EXI-STR'),
            amount=amount,
            currency=final_currency,
            status='PENDING',
            period_start=today,
            period_end=period_end,
            notes=f'Stripe checkout for {plan.name} ({billing_cycle}, {final_currency})',
        )
        try:
            sess = create_stripe_checkout_session(inv, sub.tenant, request.user, success_url, cancel_url)
        except Exception as exc:
            inv.status = 'VOID'
            inv.rejected_reason = str(exc)[:220]
            inv.save(update_fields=['status', 'rejected_reason'])
            return Response({'error': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

        inv.gateway_order_id = sess['session_id']
        inv.payment_ref = sess['session_id']
        inv.save(update_fields=['gateway_order_id', 'payment_ref'])

        return Response({
            **sess,
            'invoice_id': inv.id,
            'invoice_number': inv.invoice_number,
            'plan_code': plan.code,
            'plan_name': plan.name,
            'billing_cycle': billing_cycle,
        })


class MySubscriptionStripeVerifyView(APIView):
    """Server-side Stripe Checkout Session verification (called on redirect return)."""
    permission_classes = [IsManagerOrAdmin]

    def post(self, request):
        tid = _resolve_request_tenant_id(request)
        session_id = str(request.data.get('session_id') or '').strip()
        if not session_id:
            return Response({'error': 'Stripe session_id is required.'}, status=status.HTTP_400_BAD_REQUEST)

        inv = TenantInvoice.objects.select_related('tenant', 'subscription', 'plan').filter(
            tenant_id=tid,
            gateway='STRIPE',
            gateway_order_id=session_id,
        ).first()
        if not inv:
            return Response({'error': 'Matching Stripe invoice not found for your workspace.'}, status=status.HTTP_404_NOT_FOUND)
        if inv.status == 'PAID':
            return Response({'success': True, 'status': 'already_paid', 'invoice_number': inv.invoice_number})

        try:
            sess = retrieve_stripe_session(session_id)
        except Exception as exc:
            return Response({'error': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

        if sess.get('payment_status') != 'paid':
            return Response(
                {'error': 'Stripe payment is not completed yet.', 'payment_status': sess.get('payment_status')},
                status=status.HTTP_400_BAD_REQUEST,
            )

        meta = sess.get('metadata') or {}
        if meta.get('tenant_id') and str(meta['tenant_id']) != str(tid):
            return Response({'error': 'Stripe session does not match your workspace.'}, status=status.HTTP_403_FORBIDDEN)

        expected_minor = int((Decimal(str(inv.amount)) * 100).quantize(Decimal('1')))
        sess_amount = sess.get('amount_total')
        sess_currency = str(sess.get('currency') or '').upper()
        if sess_amount is not None and abs(int(sess_amount) - expected_minor) > 1:
            return Response({'error': 'Stripe payment amount mismatch.'}, status=status.HTTP_400_BAD_REQUEST)
        if sess_currency and sess_currency != str(inv.currency or 'USD').upper():
            return Response({'error': 'Stripe payment currency mismatch.'}, status=status.HTTP_400_BAD_REQUEST)

        pay_intent = str(sess.get('payment_intent') or session_id)
        inv, _ = activate_invoice_payment(
            inv.id,
            payment_ref=pay_intent,
            gateway_payment_id=pay_intent,
            source_note=f'Verified Stripe session ({session_id})',
        )
        record_audit_log(
            action='SETTINGS_UPDATE',
            summary=f'Paid SaaS invoice {inv.invoice_number} via Stripe ({pay_intent})',
            request=request,
            target_model='TenantInvoice',
            target_id=str(inv.id),
        )
        sub = get_tenant_subscription(tid, auto_create=True)
        return Response({
            'success': True,
            'message': f'{sub.plan.name} ({sub.billing_cycle}) is now active.',
            'invoice_number': inv.invoice_number,
            'status': sub.status,
            'plan_code': sub.plan.code,
            'current_period_end': sub.current_period_end.isoformat() if sub.current_period_end else None,
        })


class MySubscriptionManualPaymentView(APIView):
    """Submit a Direct UPI / Bank Transfer UTR reference (or payment request) for Platform Owner approval."""
    permission_classes = [IsManagerOrAdmin]

    def post(self, request):
        if not _is_tenant_owner_user(request.user):
            return Response({'error': 'Only Tenant Admins or CEOs can submit subscription payments.'}, status=status.HTTP_403_FORBIDDEN)

        tid = _resolve_request_tenant_id(request)
        if not tid:
            return Response({'error': 'No tenant workspace found.'}, status=status.HTTP_404_NOT_FOUND)

        plan_code = str(request.data.get('plan_code') or '').strip().upper()
        billing_cycle = str(request.data.get('billing_cycle') or 'MONTHLY').strip().upper()
        currency = str(request.data.get('currency') or 'INR').strip().upper()
        method = str(request.data.get('method') or 'MANUAL_UPI').strip().upper()
        utr_ref = str(request.data.get('utr_ref') or request.data.get('reference') or '').strip()
        notes = str(request.data.get('notes') or '').strip()

        if billing_cycle not in ('MONTHLY', 'YEARLY'):
            billing_cycle = 'MONTHLY'
        if currency not in ('INR', 'USD'):
            currency = 'INR'
        if method not in ('MANUAL_UPI', 'MANUAL_BANK'):
            method = 'MANUAL_UPI'
        if len(utr_ref) < 4:
            return Response({'error': 'Please enter a valid UTR / transaction reference number (at least 4 characters).'}, status=status.HTTP_400_BAD_REQUEST)

        ensure_default_plans()
        plan = SubscriptionPlan.objects.filter(code__iexact=plan_code, is_active=True).first()
        if not plan:
            return Response({'error': 'Invalid subscription plan selected.'}, status=status.HTTP_400_BAD_REQUEST)

        amount, final_currency = get_plan_price_for_currency(plan, billing_cycle, currency)
        sub = get_tenant_subscription(tid, auto_create=True)
        today = timezone.localdate()
        period_end = today + timedelta(days=365 if billing_cycle == 'YEARLY' else 30)

        inv = TenantInvoice.objects.create(
            tenant=sub.tenant,
            subscription=sub,
            plan=plan,
            billing_cycle=billing_cycle,
            gateway=method,
            invoice_number=generate_invoice_number('EXI-MNL'),
            amount=amount,
            currency=final_currency,
            status='AWAITING_APPROVAL',
            period_start=today,
            period_end=period_end,
            payment_proof_ref=utr_ref[:140],
            payment_proof_notes=notes[:500],
            notes=f'Manual {method} proof submitted for {plan.name} ({billing_cycle})',
        )

        create_platform_event_notification(
            tenant=sub.tenant,
            subscription=sub,
            notif_type='PAYMENT_PROOF_SUBMITTED',
            severity='URGENT',
            title=f'Verify payment: {sub.tenant.name} ({final_currency} {amount})',
            message=f'Invoice {inv.invoice_number} for {plan.name} ({billing_cycle}). Method: {method}. UTR / Ref: {utr_ref}. {notes}',
            dedup_key=f'proof:{inv.id}',
            initial_status='UNREAD',
            send_email=True,
        )

        return Response({
            'success': True,
            'message': 'Payment reference submitted! Our team will verify and activate your plan shortly.',
            'invoice': TenantInvoiceSerializer(inv).data,
        }, status=status.HTTP_201_CREATED)


class SubscriptionInvoiceReceiptView(APIView):
    """Printable HTML receipt for a TenantInvoice (tenant-isolated, or Platform Owner)."""
    permission_classes = [IsManagerOrAdmin]

    def get(self, request, pk):
        inv = TenantInvoice.objects.select_related('tenant', 'subscription__plan', 'plan').filter(id=pk).first()
        if not inv:
            return Response({'error': 'Invoice not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not is_global_admin(request.user):
            tid = _resolve_request_tenant_id(request)
            if not tid or inv.tenant_id != tid:
                return Response({'error': 'Forbidden.'}, status=status.HTTP_403_FORBIDDEN)

        cfg = PlatformWebsiteConfig.get_solo()
        plan_name = inv.plan.name if inv.plan else (inv.subscription.plan.name if inv.subscription and inv.subscription.plan else '-')
        paid_str = timezone.localtime(inv.paid_at).strftime('%d %b %Y, %I:%M %p') if inv.paid_at else 'Pending'
        symbol = '$' if inv.currency == 'USD' else '₹'
        html = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Invoice {escape(inv.invoice_number)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; color: #0f172a; margin: 32px; background: #fff; }}
  .box {{ max-width: 720px; margin: 0 auto; border: 1px solid #e2e8f0; border-radius: 12px; padding: 32px; }}
  .top {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 1px solid #e2e8f0; padding-bottom: 20px; }}
  h1 {{ margin: 0; font-size: 20px; }}
  .muted {{ color: #64748b; font-size: 12px; }}
  .badge {{ display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 11px; font-weight: 600; background: {'#dcfce7' if inv.status == 'PAID' else '#fef3c7'}; color: {'#166534' if inv.status == 'PAID' else '#92400e'}; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 24px; font-size: 13px; }}
  th, td {{ text-align: left; padding: 10px 8px; border-bottom: 1px solid #e2e8f0; }}
  .right {{ text-align: right; }}
  .total {{ font-size: 18px; font-weight: 700; }}
  .print-btn {{ margin-top: 24px; padding: 8px 16px; border: 1px solid #0f172a; background: #0f172a; color: #fff; border-radius: 8px; cursor: pointer; }}
  @media print {{ .print-btn {{ display: none; }} body {{ margin: 0; }} .box {{ border: none; }} }}
</style></head><body><div class="box">
  <div class="top">
    <div>
      <h1>{escape(cfg.company_legal_name or cfg.brand_name)}</h1>
      <div class="muted">{escape(cfg.company_address or '')}</div>
      {f'<div class="muted">GSTIN: {escape(cfg.company_gstin)}</div>' if cfg.company_gstin else ''}
      {f'<div class="muted">{escape(cfg.sales_email)} {escape(cfg.sales_phone)}</div>' if (cfg.sales_email or cfg.sales_phone) else ''}
    </div>
    <div style="text-align:right">
      <div style="font-family:monospace;font-weight:700">{escape(inv.invoice_number)}</div>
      <div style="margin-top:6px"><span class="badge">{escape(inv.status)}</span></div>
      <div class="muted" style="margin-top:6px">Issued: {escape(timezone.localtime(inv.created_at).strftime('%d %b %Y'))}</div>
    </div>
  </div>
  <div style="margin-top:20px;font-size:13px">
    <div class="muted">Billed To</div>
    <div style="font-weight:600;margin-top:2px">{escape(inv.tenant.name)}</div>
    <div class="muted">Workspace: {escape(inv.tenant.slug)}</div>
  </div>
  <table>
    <thead><tr><th>Description</th><th>Cycle</th><th>Gateway</th><th class="right">Amount</th></tr></thead>
    <tbody>
      <tr>
        <td>{escape(plan_name)} Subscription<br><span class="muted">{escape(str(inv.period_start or '-'))} to {escape(str(inv.period_end or '-'))}</span></td>
        <td>{escape(inv.billing_cycle)}</td>
        <td>{escape(inv.get_gateway_display())}</td>
        <td class="right">{symbol}{inv.amount:,.2f} {escape(inv.currency)}</td>
      </tr>
      <tr><td colspan="3" class="right"><strong>Total</strong></td><td class="right total">{symbol}{inv.amount:,.2f}</td></tr>
    </tbody>
  </table>
  <div class="muted" style="margin-top:20px">
    Paid at: {escape(paid_str)} | Reference: {escape(inv.payment_ref or inv.payment_proof_ref or '-')}
  </div>
  <button class="print-btn" onclick="window.print()">Print / Save PDF</button>
</div></body></html>"""
        return HttpResponse(html, content_type='text/html; charset=utf-8')


class RazorpaySubscriptionWebhookView(APIView):
    """
    HMAC-SHA256 verified Razorpay webhook handling BOTH one-time orders
    (payment.captured / order.paid) and recurring subscriptions (subscription.*).
    """
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        signature = request.headers.get('X-Razorpay-Signature') or ''
        raw_body = request.body or b''
        if not verify_razorpay_webhook_signature(raw_body, signature):
            return Response({'error': 'Invalid or unconfigured webhook signature.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            payload = json.loads(raw_body.decode('utf-8'))
        except Exception:
            return Response({'error': 'Invalid JSON payload.'}, status=status.HTTP_400_BAD_REQUEST)

        # Deduplicate repeated Razorpay webhook deliveries using X-Razorpay-Event-Id
        from django.core.cache import cache
        event_id = str(request.headers.get('X-Razorpay-Event-Id') or '').strip()
        if event_id:
            dedup_key = f'rzp_wh_evt:{event_id[:120]}'
            try:
                if not cache.add(dedup_key, '1', timeout=86400):
                    return Response({'status': 'duplicate_ignored', 'event_id': event_id})
            except Exception:
                pass

        event = str(payload.get('event') or '').strip()
        p_body = payload.get('payload') or {}

        # Handle Checkout Order payments (prevents missed activations if browser closes early)
        if event in ('payment.captured', 'order.paid'):
            payment_entity = (p_body.get('payment') or {}).get('entity') or {}
            order_entity = (p_body.get('order') or {}).get('entity') or {}
            rzp_order_id = str(payment_entity.get('order_id') or order_entity.get('id') or '').strip()
            rzp_pay_id = str(payment_entity.get('id') or '').strip()
            pay_status = str(payment_entity.get('status') or '').lower()
            if payment_entity and pay_status and pay_status != 'captured':
                return Response({'status': 'ignored', 'reason': f'payment status {pay_status}'})
            if rzp_order_id:
                inv = TenantInvoice.objects.filter(gateway='RAZORPAY', gateway_order_id=rzp_order_id).first()
                if inv:
                    expected_paise = int((Decimal(str(inv.amount)) * 100).quantize(Decimal('1')))
                    raw_amt = payment_entity.get('amount') or order_entity.get('amount_paid') or order_entity.get('amount')
                    raw_curr = str(payment_entity.get('currency') or order_entity.get('currency') or '').upper()
                    if raw_amt is not None and abs(int(raw_amt) - expected_paise) > 1:
                        return Response({'error': 'Webhook payment amount mismatch.'}, status=status.HTTP_400_BAD_REQUEST)
                    if raw_curr and raw_curr != str(inv.currency or 'INR').upper():
                        return Response({'error': 'Webhook payment currency mismatch.'}, status=status.HTTP_400_BAD_REQUEST)
                    inv, _ = activate_invoice_payment(
                        inv.id,
                        payment_ref=rzp_pay_id or rzp_order_id,
                        gateway_payment_id=rzp_pay_id,
                        source_note=f'Webhook {event}',
                    )
                    return Response({'status': 'ok', 'event': event, 'invoice': inv.invoice_number})
            return Response({'status': 'ignored', 'reason': 'no matching invoice'})

        sub_entity = (p_body.get('subscription') or {}).get('entity') or {}
        rzp_sub_id = str(sub_entity.get('id') or '').strip()
        if not rzp_sub_id:
            return Response({'status': 'ignored', 'reason': 'no subscription id'})

        now = timezone.now()
        with transaction.atomic():
            sub = (
                TenantSubscription.objects.select_for_update(of=('self',))
                .select_related('tenant', 'plan')
                .filter(razorpay_subscription_id=rzp_sub_id)
                .first()
            )
            if not sub:
                return Response({'status': 'ignored', 'reason': 'subscription not found'})

            if event in ('subscription.activated', 'subscription.charged', 'subscription.resumed'):
                days = 365 if sub.billing_cycle == 'YEARLY' else 30
                if event == 'subscription.charged':
                    payment_entity = (p_body.get('payment') or {}).get('entity') or {}
                    pay_id = str(payment_entity.get('id') or '').strip()
                    pay_status = str(payment_entity.get('status') or '').lower()
                    if payment_entity and pay_status and pay_status != 'captured':
                        return Response({'status': 'ignored', 'reason': f'payment status {pay_status}'})
                    if pay_id and TenantInvoice.objects.filter(payment_ref=pay_id).exists():
                        return Response({'status': 'already_processed', 'event': event, 'payment_id': pay_id})

                    base = sub.current_period_end if (sub.current_period_end and sub.current_period_end > now) else now
                    sub.status = 'ACTIVE'
                    sub.current_period_end = base + timedelta(days=days)
                    sub.save(update_fields=['status', 'current_period_end', 'updated_at'])

                    raw_amt = payment_entity.get('amount')
                    amt = (Decimal(str(raw_amt)) / Decimal('100')) if raw_amt else (
                        sub.plan.price_yearly if sub.billing_cycle == 'YEARLY' else sub.plan.price_monthly
                    )
                    period_start = timezone.localtime(base).date()
                    period_end = timezone.localtime(sub.current_period_end).date()
                    TenantInvoice.objects.create(
                        tenant=sub.tenant,
                        subscription=sub,
                        plan=sub.plan,
                        billing_cycle=sub.billing_cycle,
                        gateway='RAZORPAY',
                        invoice_number=generate_invoice_number('EXI-RZP'),
                        amount=amt,
                        currency='INR',
                        status='PAID',
                        period_start=period_start,
                        period_end=period_end,
                        paid_at=now,
                        payment_ref=pay_id or rzp_sub_id,
                        gateway_payment_id=pay_id,
                        notes=f'Auto-recorded via Razorpay event {event}',
                    )
                else:
                    base = sub.current_period_end if (sub.current_period_end and sub.current_period_end > now) else now
                    sub.status = 'ACTIVE'
                    if not sub.current_period_end or sub.current_period_end <= now:
                        sub.current_period_end = base + timedelta(days=days)
                    sub.save(update_fields=['status', 'current_period_end', 'updated_at'])
            elif event == 'subscription.pending':
                sub.status = 'PAST_DUE'
                sub.save(update_fields=['status', 'updated_at'])
            elif event in ('subscription.halted', 'subscription.cancelled'):
                sub.status = 'SUSPENDED'
                sub.save(update_fields=['status', 'updated_at'])

        return Response({'status': 'ok', 'event': event, 'subscription_status': sub.status})


class StripeSubscriptionWebhookView(APIView):
    """
    HMAC-SHA256 verified Stripe webhook (checkout.session.completed / async_payment_succeeded).
    Set STRIPE_WEBHOOK_SECRET in backend .env to enable.
    """
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        sig_header = request.headers.get('Stripe-Signature') or ''
        raw_body = request.body or b''
        if not verify_stripe_webhook_signature(raw_body, sig_header):
            return Response({'error': 'Invalid or unconfigured Stripe webhook signature.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            event = json.loads(raw_body.decode('utf-8'))
        except Exception:
            return Response({'error': 'Invalid JSON payload.'}, status=status.HTTP_400_BAD_REQUEST)

        ev_type = str(event.get('type') or '').strip()
        if ev_type not in ('checkout.session.completed', 'checkout.session.async_payment_succeeded'):
            return Response({'status': 'ignored', 'event': ev_type})

        session_obj = (event.get('data') or {}).get('object') or {}
        if session_obj.get('payment_status') != 'paid':
            return Response({'status': 'ignored', 'reason': 'payment not paid'})

        session_id = str(session_obj.get('id') or '').strip()
        pay_intent = str(session_obj.get('payment_intent') or session_id).strip()
        inv = TenantInvoice.objects.filter(gateway='STRIPE', gateway_order_id=session_id).first()
        if not inv:
            return Response({'status': 'ignored', 'reason': 'invoice not found'})

        expected_minor = int((Decimal(str(inv.amount)) * 100).quantize(Decimal('1')))
        sess_amount = session_obj.get('amount_total')
        sess_currency = str(session_obj.get('currency') or '').upper()
        if sess_amount is not None and abs(int(sess_amount) - expected_minor) > 1:
            return Response({'error': 'Stripe webhook amount mismatch.'}, status=status.HTTP_400_BAD_REQUEST)
        if sess_currency and sess_currency != str(inv.currency or 'USD').upper():
            return Response({'error': 'Stripe webhook currency mismatch.'}, status=status.HTTP_400_BAD_REQUEST)

        inv, _ = activate_invoice_payment(
            inv.id,
            payment_ref=pay_intent,
            gateway_payment_id=pay_intent,
            source_note=f'Stripe webhook {ev_type}',
        )
        return Response({'status': 'ok', 'event': ev_type, 'invoice': inv.invoice_number})


class PlatformOverviewView(APIView):
    """Platform owner SaaS KPI summary (active companies, expiring soon, alerts, revenue, open tickets)."""
    permission_classes = [IsPlatformOwner]

    def get(self, request):
        from saas.models import SupportTicket

        ensure_default_plans()
        _safe_sync_notifications()

        tenants = list(Tenant.objects.all().order_by('id'))
        active_tenants = 0
        trial_tenants = 0
        past_due_tenants = 0
        suspended_tenants = 0
        expiring_soon_count = 0
        expired_count = 0
        mrr = Decimal('0.00')
        plan_counts = {}
        total_stores = 0
        total_staff = 0

        for t in tenants:
            sub = get_tenant_subscription(t.id, auto_create=True)
            usage = get_tenant_usage(t.id)
            timing = compute_subscription_timing(sub)
            total_stores += usage['total_stores']
            total_staff += usage['active_staff']
            plan_counts[sub.plan.code] = plan_counts.get(sub.plan.code, 0) + 1
            days_left = timing['days_left']

            if t.is_active and sub.status != 'SUSPENDED' and days_left is not None and t.slug != 'default':
                if days_left < 0:
                    expired_count += 1
                elif days_left <= 7:
                    expiring_soon_count += 1

            if not t.is_active or sub.status == 'SUSPENDED':
                suspended_tenants += 1
            elif sub.status == 'TRIAL':
                trial_tenants += 1
            elif sub.status == 'PAST_DUE':
                past_due_tenants += 1
            elif sub.status == 'LIFETIME' or sub.plan.is_lifetime:
                active_tenants += 1
            else:
                active_tenants += 1
                monthly_val = (
                    (sub.plan.price_yearly / Decimal('12'))
                    if sub.billing_cycle == 'YEARLY' and sub.plan.price_yearly > 0
                    else sub.plan.price_monthly
                )
                mrr += monthly_val

        total_paid_inr = TenantInvoice.objects.filter(status='PAID', currency='INR').aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
        total_paid_usd = TenantInvoice.objects.filter(status='PAID', currency='USD').aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
        pending_approvals = TenantInvoice.objects.filter(status='AWAITING_APPROVAL').count()
        open_tickets = SupportTicket.objects.filter(status__in=('OPEN', 'IN_PROGRESS', 'WAITING_CUSTOMER')).count()
        urgent_tickets = SupportTicket.objects.filter(priority='URGENT', status__in=('OPEN', 'IN_PROGRESS')).count()
        unread_alerts = PlatformNotification.objects.filter(status__in=('UNREAD', 'CALL_PENDING')).count()
        urgent_alerts = PlatformNotification.objects.filter(severity='URGENT', status__in=('UNREAD', 'CALL_PENDING')).count()

        return Response({
            'total_tenants': len(tenants),
            'active_tenants': active_tenants,
            'trial_tenants': trial_tenants,
            'past_due_tenants': past_due_tenants,
            'suspended_tenants': suspended_tenants,
            'expiring_soon_count': expiring_soon_count,
            'expired_count': expired_count,
            'mrr_estimate': float(round(mrr, 2)),
            'total_revenue_paid': float(total_paid_inr),
            'total_revenue_paid_usd': float(total_paid_usd),
            'pending_approvals_count': pending_approvals,
            'total_stores': total_stores,
            'total_staff': total_staff,
            'open_tickets_count': open_tickets,
            'urgent_tickets_count': urgent_tickets,
            'unread_alerts_count': unread_alerts,
            'urgent_alerts_count': urgent_alerts,
            'plan_counts': plan_counts,
        })


class PlatformNotificationsView(APIView):
    """Trial expiry / call follow-up / payment proof / new signup alert queue."""
    permission_classes = [IsPlatformOwner]

    def get(self, request):
        _safe_sync_notifications()
        qs = PlatformNotification.objects.select_related('tenant', 'subscription__plan').order_by('-created_at', '-id')
        st = (request.query_params.get('status') or '').strip().upper()
        if st == 'ACTIONABLE':
            qs = qs.filter(status__in=('UNREAD', 'CALL_PENDING'))
        elif st and st != 'ALL':
            qs = qs.filter(status=st)
        sev = (request.query_params.get('severity') or '').strip().upper()
        if sev and sev != 'ALL':
            qs = qs.filter(severity=sev)

        all_qs = PlatformNotification.objects.all()
        summary = {
            'unread_count': all_qs.filter(status='UNREAD').count(),
            'call_pending_count': all_qs.filter(status='CALL_PENDING').count(),
            'called_count': all_qs.filter(status='CALLED').count(),
            'resolved_count': all_qs.filter(status='RESOLVED').count(),
            'urgent_count': all_qs.filter(severity='URGENT', status__in=('UNREAD', 'CALL_PENDING')).count(),
        }
        return Response({
            'notifications': PlatformNotificationSerializer(qs[:200], many=True).data,
            'summary': summary,
        })


class PlatformNotificationDetailView(APIView):
    """Update notification call status or log follow-up notes."""
    permission_classes = [IsPlatformOwner]

    def patch(self, request, pk):
        notif = PlatformNotification.objects.filter(id=pk).first()
        if not notif:
            return Response({'error': 'Notification not found.'}, status=status.HTTP_404_NOT_FOUND)
        data = request.data
        if 'status' in data:
            st = str(data['status']).upper()
            if st in dict(PlatformNotification.STATUS_CHOICES):
                notif.status = st
                if st in ('CALLED', 'RESOLVED'):
                    notif.contacted_at = timezone.now()
                    notif.contacted_by = request.user
        if 'call_notes' in data:
            notif.call_notes = str(data['call_notes'] or '')[:1000]
        notif.save()
        return Response(PlatformNotificationSerializer(notif).data)


class PlatformNotificationSyncView(APIView):
    """Manually trigger trial & plan expiry scan right now."""
    permission_classes = [IsPlatformOwner]

    def post(self, request):
        created = sync_subscription_expiry_notifications(send_email=True)
        return Response({'created_count': created, 'message': f'Scan complete — {created} new alert(s) generated.'})


class PlatformWebsiteConfigView(APIView):
    """GET/PATCH dynamic website CMS & offline payment details + read-only .env gateway status."""
    permission_classes = [IsPlatformOwner]

    def get(self, request):
        cfg = PlatformWebsiteConfig.get_solo()
        return Response({
            'config': PlatformWebsiteConfigSerializer(cfg).data,
            'gateways': get_gateway_availability(),
        })

    def patch(self, request):
        cfg = PlatformWebsiteConfig.get_solo()
        ser = PlatformWebsiteConfigSerializer(cfg, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response({
            'config': ser.data,
            'gateways': get_gateway_availability(),
            'message': 'Website configuration updated live.',
        })


class PlatformTenantsView(APIView):
    """List all tenants with exact days remaining, owner info, subscription & usage."""
    permission_classes = [IsPlatformOwner]

    def _serialize_tenant(self, tenant):
        from saas.models import SupportTicket

        sub = get_tenant_subscription(tenant.id, auto_create=True)
        usage = get_tenant_usage(tenant.id)
        timing = compute_subscription_timing(sub)
        owner = (
            User.objects.filter(tenant_id=tenant.id, role='ADMIN')
            .order_by('id')
            .only('name', 'email', 'phone')
            .first()
        )
        open_tickets = SupportTicket.objects.filter(
            tenant_id=tenant.id, status__in=('OPEN', 'IN_PROGRESS', 'WAITING_CUSTOMER')
        ).count()
        return {
            'id': tenant.id,
            'name': tenant.name,
            'slug': tenant.slug,
            'is_active': tenant.is_active,
            'onboarding_completed': tenant.onboarding_completed,
            'created_at': tenant.created_at,
            'owner': {
                'name': owner.name or owner.email or owner.phone,
                'email': owner.email or '',
                'phone': owner.phone or '',
            } if owner else None,
            'open_tickets': open_tickets,
            'subscription': {
                'id': sub.id,
                'plan_code': sub.plan.code,
                'plan_name': sub.plan.name,
                'max_super_stores': sub.plan.max_super_stores,
                'max_dark_stores': sub.plan.max_dark_stores,
                'max_mega_stores': sub.plan.max_mega_stores,
                'max_counters': int(getattr(sub.plan, 'max_counters', 5) or 5),
                'price_monthly': float(sub.plan.price_monthly),
                'status': sub.status,
                'billing_cycle': sub.billing_cycle,
                'preferred_currency': sub.preferred_currency or 'INR',
                'started_at': sub.started_at,
                'trial_ends_at': sub.trial_ends_at,
                'current_period_end': sub.current_period_end,
                'days_left': timing['days_left'],
                'notes': sub.notes,
            },
            'usage': usage,
        }

    def get(self, request):
        ensure_default_plans()
        search = (request.query_params.get('search') or request.query_params.get('q') or '').strip()
        qs = Tenant.objects.all().order_by('-created_at', '-id')
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(slug__icontains=search))
        return Response([self._serialize_tenant(t) for t in qs])

    def post(self, request):
        data = request.data
        name = str(data.get('name') or '').strip()
        if not name:
            return Response({'error': 'Company / tenant name is required.'}, status=status.HTTP_400_BAD_REQUEST)

        raw_slug = str(data.get('slug') or '').strip() or slugify(name)
        slug = slugify(raw_slug)[:60] or f'tenant-{uuid.uuid4().hex[:6]}'
        if Tenant.objects.filter(slug=slug).exists():
            return Response({'error': f'Slug "{slug}" is already taken.'}, status=status.HTTP_400_BAD_REQUEST)

        ensure_default_plans()
        plan_code = str(data.get('plan_code') or 'OFFLINE_POS').strip()
        plan = SubscriptionPlan.objects.filter(code=plan_code, is_active=True).first()
        if not plan:
            return Response({'error': 'Invalid plan_code.'}, status=status.HTTP_400_BAD_REQUEST)

        sub_status = str(data.get('status') or ('LIFETIME' if plan.is_lifetime else 'TRIAL')).upper()
        if sub_status not in ('TRIAL', 'ACTIVE', 'LIFETIME', 'PAST_DUE', 'SUSPENDED'):
            sub_status = 'LIFETIME' if plan.is_lifetime else 'TRIAL'
        billing_cycle = str(data.get('billing_cycle') or ('LIFETIME' if plan.is_lifetime else 'MONTHLY')).upper()
        if billing_cycle not in ('MONTHLY', 'YEARLY', 'LIFETIME'):
            billing_cycle = 'LIFETIME' if plan.is_lifetime else 'MONTHLY'
        if sub_status == 'LIFETIME' or plan.is_lifetime:
            sub_status = 'LIFETIME'
            billing_cycle = 'LIFETIME'

        owner_phone = str(data.get('owner_phone') or '').strip()
        owner_name = str(data.get('owner_name') or '').strip() or f'{name} Owner'
        owner_email = str(data.get('owner_email') or '').strip().lower() or None
        owner_password = str(data.get('owner_password') or '').strip()

        if owner_phone and User.objects.filter(phone=owner_phone).exists():
            return Response({'error': f'Owner phone "{owner_phone}" is already registered.'}, status=status.HTTP_400_BAD_REQUEST)
        if owner_email and User.objects.filter(email=owner_email).exists():
            return Response({'error': f'Owner email "{owner_email}" is already registered.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            tenant = Tenant.objects.create(
                name=name,
                slug=slug,
                is_active=True,
                license_plan=plan.code,
            )
            now = timezone.now()
            if sub_status == 'LIFETIME':
                trial_ends = None
                period_end = None
            else:
                trial_days = int(plan.trial_days or 30)
                trial_ends = now + timedelta(days=trial_days) if sub_status == 'TRIAL' else None
                period_end = trial_ends if trial_ends else (now + timedelta(days=365 if billing_cycle == 'YEARLY' else 30))
            TenantSubscription.objects.create(
                tenant=tenant,
                plan=plan,
                status=sub_status,
                billing_cycle=billing_cycle,
                trial_ends_at=trial_ends,
                current_period_end=period_end,
                notes=str(data.get('notes') or '').strip(),
            )
            created_owner = None
            if owner_phone:
                created_owner = User.objects.create(
                    phone=owner_phone,
                    name=owner_name,
                    email=owner_email,
                    role='ADMIN',
                    designation='Owner / Admin',
                    is_staff=True,
                    is_active=True,
                    tenant=tenant,
                )
                if owner_password:
                    created_owner.set_password(owner_password)
                else:
                    created_owner.set_unusable_password()
                created_owner.save()

            default_store = _provision_default_single_store(
                tenant,
                created_owner,
                business_type=str(data.get('business_type') or ''),
                address=str(data.get('address') or data.get('business_address') or ''),
                phone=owner_phone,
                email=owner_email or '',
                gstin=str(data.get('gstin') or ''),
            )

            record_audit_log(
                action='SETTINGS_UPDATE',
                summary=f'Onboarded SaaS tenant "{tenant.name}" on {plan.code} ({sub_status})',
                request=request,
                target_model='Tenant',
                target_id=str(tenant.id),
                changes={'plan_code': plan.code, 'status': sub_status, 'owner_phone': owner_phone or None, 'store_id': default_store.id},
            )

        res = self._serialize_tenant(tenant)
        res['store'] = {'id': default_store.id, 'name': default_store.name, 'short_code': default_store.short_code}
        if created_owner:
            res['owner_created'] = {'id': created_owner.id, 'phone': created_owner.phone, 'name': created_owner.name}
        return Response(res, status=status.HTTP_201_CREATED)


class PlatformTenantDetailView(APIView):
    """Update a tenant's plan, billing status, trial window, owner password, or active state."""
    permission_classes = [IsPlatformOwner]

    def patch(self, request, pk):
        tenant = Tenant.objects.filter(id=pk).first()
        if not tenant:
            return Response({'error': 'Tenant not found.'}, status=status.HTTP_404_NOT_FOUND)
        sub = get_tenant_subscription(tenant.id, auto_create=True)
        data = request.data
        changes = {}

        if 'name' in data and str(data['name']).strip():
            tenant.name = str(data['name']).strip()
            changes['name'] = tenant.name

        if 'is_active' in data:
            if tenant.slug == 'default' and not bool(data['is_active']):
                return Response({'error': 'Cannot deactivate the primary default platform tenant.'}, status=status.HTTP_400_BAD_REQUEST)
            tenant.is_active = bool(data['is_active'])
            changes['is_active'] = tenant.is_active

        if 'plan_code' in data:
            plan = SubscriptionPlan.objects.filter(code=str(data['plan_code']).strip()).first()
            if not plan:
                return Response({'error': 'Invalid plan_code.'}, status=status.HTTP_400_BAD_REQUEST)
            sub.plan = plan
            tenant.license_plan = plan.code
            changes['plan_code'] = plan.code

        if 'status' in data:
            st = str(data['status']).upper()
            if st not in ('TRIAL', 'ACTIVE', 'LIFETIME', 'PAST_DUE', 'SUSPENDED'):
                return Response({'error': 'Invalid subscription status.'}, status=status.HTTP_400_BAD_REQUEST)
            if tenant.slug == 'default' and st == 'SUSPENDED':
                return Response({'error': 'Cannot suspend the primary default tenant.'}, status=status.HTTP_400_BAD_REQUEST)
            sub.status = st
            if st == 'LIFETIME':
                sub.billing_cycle = 'LIFETIME'
                sub.trial_ends_at = None
                sub.current_period_end = None
            changes['status'] = st

        if 'billing_cycle' in data:
            bc = str(data['billing_cycle']).upper()
            if bc in ('MONTHLY', 'YEARLY', 'LIFETIME'):
                sub.billing_cycle = bc
                if bc == 'LIFETIME':
                    sub.status = 'LIFETIME'
                    sub.trial_ends_at = None
                    sub.current_period_end = None
                changes['billing_cycle'] = bc

        if 'extend_days' in data:
            try:
                days = int(data['extend_days'])
            except (TypeError, ValueError):
                return Response({'error': 'extend_days must be an integer.'}, status=status.HTTP_400_BAD_REQUEST)
            if days > 0:
                base = sub.current_period_end if (sub.current_period_end and sub.current_period_end > timezone.now()) else timezone.now()
                sub.current_period_end = base + timedelta(days=days)
                if sub.status == 'TRIAL':
                    t_base = sub.trial_ends_at if (sub.trial_ends_at and sub.trial_ends_at > timezone.now()) else timezone.now()
                    sub.trial_ends_at = t_base + timedelta(days=days)
                changes['extend_days'] = days

        if 'set_days_left' in data and data['set_days_left'] not in (None, ''):
            try:
                exact_days = int(data['set_days_left'])
            except (TypeError, ValueError):
                return Response({'error': 'set_days_left must be an integer.'}, status=status.HTTP_400_BAD_REQUEST)
            target_dt = timezone.now() + timedelta(days=exact_days)
            sub.current_period_end = target_dt
            if sub.status == 'TRIAL':
                sub.trial_ends_at = target_dt
            changes['set_days_left'] = exact_days

        if 'owner_new_password' in data and str(data['owner_new_password'] or '').strip():
            new_pw = str(data['owner_new_password']).strip()
            if len(new_pw) < 6:
                return Response({'error': 'Owner password must be at least 6 characters.'}, status=status.HTTP_400_BAD_REQUEST)
            owner = User.objects.filter(tenant_id=tenant.id, role='ADMIN').order_by('id').first()
            if not owner:
                return Response({'error': 'No owner admin account found for this company.'}, status=status.HTTP_404_NOT_FOUND)
            owner.set_password(new_pw)
            owner.save(update_fields=['password'])
            changes['owner_password_reset'] = owner.email or owner.phone

        if 'notes' in data:
            sub.notes = str(data['notes'] or '')

        tenant.save()
        sub.save()

        timing = compute_subscription_timing(sub)
        record_audit_log(
            action='SETTINGS_UPDATE',
            summary=f'Updated SaaS tenant "{tenant.name}" subscription',
            request=request,
            target_model='Tenant',
            target_id=str(tenant.id),
            changes=changes,
        )
        return Response({
            'id': tenant.id,
            'name': tenant.name,
            'slug': tenant.slug,
            'is_active': tenant.is_active,
            'subscription': {
                'id': sub.id,
                'plan_code': sub.plan.code,
                'plan_name': sub.plan.name,
                'status': sub.status,
                'billing_cycle': sub.billing_cycle,
                'trial_ends_at': sub.trial_ends_at,
                'current_period_end': sub.current_period_end,
                'days_left': timing['days_left'],
                'notes': sub.notes,
            },
            'usage': get_tenant_usage(tenant.id),
        })

    def delete(self, request, pk):
        tenant = Tenant.objects.filter(id=pk).first()
        if not tenant:
            return Response({'error': 'Tenant not found.'}, status=status.HTTP_404_NOT_FOUND)
        if tenant.slug == 'default':
            return Response({'error': 'Cannot delete the primary default platform tenant.'}, status=status.HTTP_400_BAD_REQUEST)
        from warehouse.models import Store
        if Store.objects.filter(tenant_id=tenant.id).exists():
            return Response(
                {'error': 'Cannot delete a company that still has stores. Suspend it instead.'},
                status=status.HTTP_409_CONFLICT,
            )
        name = tenant.name
        tenant.delete()
        return Response({'deleted': True, 'name': name})


class PlatformPlanDetailView(APIView):
    """Delete an unused SaaS plan."""
    permission_classes = [IsPlatformOwner]

    def delete(self, request, pk):
        plan = SubscriptionPlan.objects.filter(id=pk).first()
        if not plan:
            return Response({'error': 'Plan not found.'}, status=status.HTTP_404_NOT_FOUND)
        used_count = plan.subscriptions.count()
        if used_count > 0:
            return Response(
                {'error': f'Cannot delete "{plan.name}" — {used_count} company(s) use it. Hide it from website instead.'},
                status=status.HTTP_409_CONFLICT,
            )
        name = plan.name
        plan.delete()
        return Response({'deleted': True, 'name': name})


class PlatformPlansView(APIView):
    permission_classes = [IsPlatformOwner]

    def get(self, request):
        ensure_default_plans()
        plans = SubscriptionPlan.objects.all().order_by('sort_order', 'price_monthly', 'id')
        return Response(SubscriptionPlanSerializer(plans, many=True).data)

    def post(self, request):
        data = dict(request.data)
        raw_code = str(data.get('code') or data.get('name') or '').strip().upper().replace('-', '_').replace(' ', '_')
        if not raw_code:
            return Response({'error': 'Plan code or name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        data['code'] = raw_code[:40]
        if SubscriptionPlan.objects.filter(code=data['code']).exists():
            return Response({'error': f'Plan code "{data["code"]}" already exists.'}, status=status.HTTP_400_BAD_REQUEST)
        data.setdefault('max_staff', -1)
        data.setdefault('trial_days', 30)
        data.setdefault('allow_whatsapp_api', True)
        data.setdefault('allow_gs1_api', True)
        data.setdefault('allow_pos', int(data.get('max_super_stores', 0)) != 0)
        data.setdefault('allow_online', int(data.get('max_dark_stores', 0)) != 0)
        data.setdefault('allow_mega_hub', int(data.get('max_mega_stores', 0)) != 0)
        ser = SubscriptionPlanSerializer(data=data)
        ser.is_valid(raise_exception=True)
        plan = ser.save()
        return Response(SubscriptionPlanSerializer(plan).data, status=status.HTTP_201_CREATED)

    def patch(self, request):
        plan_id = request.data.get('id')
        plan = SubscriptionPlan.objects.filter(id=plan_id).first()
        if not plan:
            return Response({'error': 'Plan not found.'}, status=status.HTTP_404_NOT_FOUND)
        payload = dict(request.data)
        if 'max_super_stores' in payload:
            payload['allow_pos'] = int(payload['max_super_stores']) != 0
        if 'max_dark_stores' in payload:
            payload['allow_online'] = int(payload['max_dark_stores']) != 0
        if 'max_mega_stores' in payload:
            payload['allow_mega_hub'] = int(payload['max_mega_stores']) != 0
            payload['allow_multi_branch'] = int(payload['max_mega_stores']) != 0
            payload['allow_hq_panel'] = int(payload['max_mega_stores']) != 0
        ser = SubscriptionPlanSerializer(plan, data=payload, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data)


class PlatformInvoicesView(APIView):
    permission_classes = [IsPlatformOwner]

    def get(self, request):
        qs = TenantInvoice.objects.select_related('tenant', 'subscription__plan', 'plan').order_by('-created_at', '-id')
        tenant_id = request.query_params.get('tenant_id')
        if tenant_id and str(tenant_id).isdigit():
            qs = qs.filter(tenant_id=int(tenant_id))
        status_p = (request.query_params.get('status') or '').strip().upper()
        if status_p and status_p != 'ALL':
            qs = qs.filter(status=status_p)
        return Response(TenantInvoiceSerializer(qs[:200], many=True).data)

    def post(self, request):
        tenant_id = request.data.get('tenant_id')
        tenant = Tenant.objects.filter(id=tenant_id).first()
        if not tenant:
            return Response({'error': 'Tenant not found.'}, status=status.HTTP_404_NOT_FOUND)
        sub = get_tenant_subscription(tenant.id, auto_create=True)
        raw_amount = request.data.get('amount')
        currency = str(request.data.get('currency') or sub.preferred_currency or 'INR').upper()
        if currency not in ('INR', 'USD'):
            currency = 'INR'
        try:
            if raw_amount not in (None, ''):
                amount = Decimal(str(raw_amount))
            else:
                amount, currency = get_plan_price_for_currency(sub.plan, sub.billing_cycle, currency)
        except Exception:
            return Response({'error': 'Invalid amount.'}, status=status.HTTP_400_BAD_REQUEST)

        today = timezone.localdate()
        period_end = None if sub.billing_cycle == 'LIFETIME' else (today + timedelta(days=365 if sub.billing_cycle == 'YEARLY' else 30))
        inv = TenantInvoice.objects.create(
            tenant=tenant,
            subscription=sub,
            plan=sub.plan,
            billing_cycle=sub.billing_cycle,
            gateway='ADMIN_MANUAL',
            invoice_number=generate_invoice_number('EXI-INV'),
            amount=amount,
            currency=currency,
            status='PENDING',
            period_start=today,
            period_end=period_end,
            notes=str(request.data.get('notes') or '').strip(),
        )
        return Response(TenantInvoiceSerializer(inv).data, status=status.HTTP_201_CREATED)


class PlatformInvoiceMarkPaidView(APIView):
    """Approve/mark paid a pending or AWAITING_APPROVAL invoice and activate its exact plan & cycle."""
    permission_classes = [IsPlatformOwner]

    def post(self, request, pk):
        inv = TenantInvoice.objects.filter(id=pk).first()
        if not inv:
            return Response({'error': 'Invoice not found.'}, status=status.HTTP_404_NOT_FOUND)
        ref = str(request.data.get('payment_ref') or inv.payment_proof_ref or 'MANUAL_APPROVED').strip()
        inv, _ = activate_invoice_payment(
            inv.id,
            payment_ref=ref,
            approved_by=request.user,
            source_note=f'Approved by {request.user.email or request.user.phone}',
        )
        # Resolve any linked proof notification
        PlatformNotification.objects.filter(dedup_key=f'proof:{inv.id}').update(status='RESOLVED')
        return Response(TenantInvoiceSerializer(inv).data)


class PlatformInvoiceRejectView(APIView):
    permission_classes = [IsPlatformOwner]

    def post(self, request, pk):
        inv = TenantInvoice.objects.filter(id=pk).first()
        if not inv:
            return Response({'error': 'Invoice not found.'}, status=status.HTTP_404_NOT_FOUND)
        if inv.status == 'PAID':
            return Response({'error': 'Cannot reject an already PAID invoice.'}, status=status.HTTP_400_BAD_REQUEST)
        reason = str(request.data.get('reason') or 'Payment reference could not be verified.').strip()
        inv.status = 'VOID'
        inv.rejected_reason = reason[:240]
        inv.save(update_fields=['status', 'rejected_reason'])
        PlatformNotification.objects.filter(dedup_key=f'proof:{inv.id}').update(status='RESOLVED', call_notes=f'Rejected: {reason[:200]}')
        return Response(TenantInvoiceSerializer(inv).data)


class PublicTenantSignupView(APIView):
    """
    Public self-service SaaS business signup.
    Starts a 100% FREE 1-month (30-day) trial — NO card required, ZERO auto-charge.
    Strictly sets is_superuser=False so platform owner privileges are never granted.
    """
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get_throttles(self):
        from rest_framework.throttling import ScopedRateThrottle
        self.throttle_scope = 'auth'
        return [ScopedRateThrottle()]

    def post(self, request):
        import re
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError as DjangoValidationError
        from rest_framework_simplejwt.tokens import RefreshToken
        from users.serializers import UserSerializer

        data = request.data if isinstance(request.data, dict) else {}
        business_name = str(data.get('business_name') or '').strip()
        owner_name = str(data.get('owner_name') or '').strip()
        email = str(data.get('email') or '').strip().lower()
        raw_phone = re.sub(r'\D', '', str(data.get('phone') or ''))
        if raw_phone.startswith('91') and len(raw_phone) == 12:
            raw_phone = raw_phone[2:]
        elif raw_phone.startswith('0') and len(raw_phone) == 11:
            raw_phone = raw_phone[1:]
        phone = raw_phone[-10:] if len(raw_phone) >= 10 else raw_phone
        password = str(data.get('password') or '')
        plan_code = str(data.get('plan_code') or 'OFFLINE_POS').strip().upper()
        billing_cycle = str(data.get('billing_cycle') or 'MONTHLY').strip().upper()
        preferred_currency = str(data.get('currency') or 'INR').strip().upper()
        if billing_cycle not in ('MONTHLY', 'YEARLY'):
            billing_cycle = 'MONTHLY'
        if preferred_currency not in ('INR', 'USD'):
            preferred_currency = 'INR'
        terms_accepted = bool(data.get('terms_accepted'))

        legal_name = str(data.get('legal_name') or business_name).strip()
        business_type = str(data.get('business_type') or 'GENERAL_GROCERY').strip()
        gstin = str(data.get('gstin') or '').strip().upper()
        business_address = str(data.get('business_address') or '').strip()
        city = str(data.get('city') or '').strip()
        state = str(data.get('state') or '').strip()
        pincode = str(data.get('pincode') or '').strip()
        country = str(data.get('country') or 'India').strip()
        device_id = str(data.get('device_id') or request.META.get('HTTP_X_EXIDASH_DEVICE') or '').strip()

        if not business_name or len(business_name) < 2:
            return Response({'error': 'Business name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not owner_name or len(owner_name) < 2:
            return Response({'error': 'Owner full name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not city or not state:
            return Response({'error': 'City and State are required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not email:
            return Response({'error': 'Valid email address is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            validate_email(email)
        except DjangoValidationError:
            return Response({'error': 'Please enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)
        if not phone or len(phone) != 10:
            return Response({'error': 'Please enter a valid 10-digit mobile number.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(password) < 6:
            return Response({'error': 'Password must be at least 6 characters.'}, status=status.HTTP_400_BAD_REQUEST)
        if not terms_accepted:
            return Response({'error': 'Please accept the Terms & Conditions to create your workspace.'}, status=status.HTTP_400_BAD_REQUEST)

        if User.objects.filter(email__iexact=email).exists():
            return Response({'error': 'An account with this email already exists. Please sign in instead.'}, status=status.HTTP_400_BAD_REQUEST)
        if User.objects.filter(phone=phone).exists():
            return Response({'error': 'An account with this mobile number already exists. Please sign in instead.'}, status=status.HTTP_400_BAD_REQUEST)

        # Require signed email OTP verification token bound strictly to this email address
        email_tok = str(data.get('email_verification_token') or '').strip()
        if not _verify_email_token(email_tok, email):
            return Response(
                {'error': 'Please verify your email address with the 6-digit OTP before activating your trial.', 'code': 'EMAIL_VERIFICATION_REQUIRED'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        terms_ver = getattr(django_settings, 'EXIDASH_TERMS_VERSION', '2026.1')
        client_ip = get_trusted_client_ip(request) or ''

        # Anti-abuse check (disposable email, Gmail alias stripping, GSTIN, phone, device_id, IP throttle)
        from saas.anti_abuse import check_trial_eligibility
        from saas.models import TrialClaim
        ok_trial, trial_err, trial_code, hashes = check_trial_eligibility(
            email=email, phone=phone, gstin=gstin, device_id=device_id, ip=client_ip,
        )
        if not ok_trial:
            return Response({'error': trial_err, 'code': trial_code}, status=status.HTTP_403_FORBIDDEN if trial_code == 'TRIAL_ALREADY_USED' else status.HTTP_400_BAD_REQUEST)

        ensure_default_plans()
        cfg = PlatformWebsiteConfig.get_solo()
        plan = (
            SubscriptionPlan.objects.filter(code__iexact=plan_code, is_active=True, is_public=True).first()
            or SubscriptionPlan.objects.filter(is_active=True, is_public=True).order_by('sort_order', 'price_monthly').first()
        )
        if not plan:
            return Response({'error': 'No active subscription plans are currently available.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        # Zero-friction 30-day trial (verified via Gmail/Email OTP + phone + GSTIN + device anti-abuse fingerprint)
        verification_paid = False
        rzp_payment_id = ''
        fee_inr = 0

        now = timezone.now()
        trial_days = int(plan.trial_days or cfg.default_trial_days or 30)

        base_slug = slugify(business_name)[:50] or 'store'
        slug = base_slug
        suffix = 1
        while Tenant.objects.filter(slug=slug).exists():
            suffix += 1
            slug = f"{base_slug[:44]}-{suffix}"

        with transaction.atomic():
            tenant = Tenant.objects.create(
                name=business_name,
                legal_name=legal_name,
                business_type=business_type,
                owner_name=owner_name,
                owner_phone=phone,
                owner_email=email,
                gstin=gstin,
                business_address=business_address,
                city=city,
                state=state,
                pincode=pincode,
                country=country,
                slug=slug,
                is_active=True,
                onboarding_completed=False,
                license_plan=plan.code,
            )
            sub = TenantSubscription.objects.create(
                tenant=tenant,
                plan=plan,
                status='TRIAL',
                billing_cycle=billing_cycle,
                preferred_currency=preferred_currency,
                started_at=now,
                trial_ends_at=now + timedelta(days=trial_days),
                current_period_end=now + timedelta(days=trial_days),
                trial_verification_paid=verification_paid,
                trial_verification_payment_id=rzp_payment_id,
                trial_verification_amount=Decimal(str(fee_inr)) if verification_paid else Decimal('0.00'),
                signup_device_hash=hashes.get('device_hash', ''),
                last_active_at=now,
            )
            TrialClaim.objects.create(
                phone_hash=hashes.get('phone_hash', ''),
                email_hash=hashes.get('email_hash', ''),
                gstin_hash=hashes.get('gstin_hash', ''),
                device_hash=hashes.get('device_hash', ''),
                payment_id=rzp_payment_id,
                signup_ip=client_ip[:64],
                tenant_slug=tenant.slug,
                plan_code=plan.code,
            )
            owner = User(
                phone=phone,
                email=email,
                name=owner_name,
                role='ADMIN',
                is_staff=True,
                is_superuser=False,  # Strictly isolated tenant admin
                tenant=tenant,
                terms_accepted_version=terms_ver,
                terms_accepted_at=now,
                terms_accepted_ip=client_ip or None,
            )
            owner.set_password(password)
            owner.save()

            full_address = ', '.join(p for p in [business_address, city, state, pincode] if p)
            default_store = _provision_default_single_store(
                tenant,
                owner,
                business_type=business_type,
                address=full_address,
                phone=phone,
                email=email,
                gstin=gstin,
            )

            refresh = RefreshToken.for_user(owner)
            user_data = UserSerializer(owner, context={'request': request}).data

        try:
            create_platform_event_notification(
                tenant=tenant,
                subscription=sub,
                notif_type='NEW_SIGNUP',
                severity='INFO',
                title=f'New {trial_days}-day trial: {tenant.name} ({city}, {state})',
                message=f'{owner_name} ({phone}, {email}) · GSTIN: {gstin or "-"} · Plan: {plan.name} ({billing_cycle}). Free trial ends {(now + timedelta(days=trial_days)).strftime("%d %b %Y")}.',
                dedup_key=f'signup:{tenant.id}',
                days_left_snapshot=trial_days,
                initial_status='UNREAD',
                send_email=True,
            )
        except Exception:
            pass

        email_sent = False
        try:
            from saas.notifications import send_tenant_welcome_download_email
            email_sent = send_tenant_welcome_download_email(
                tenant, sub, owner_email=email, owner_name=owner_name, trigger='SIGNUP',
            )
        except Exception:
            pass

        site_url = _site_base_url()
        return Response(
            {
                'success': True,
                'message': f'Store workspace "{tenant.name}" created with a {trial_days}-day trial!',
                'token': str(refresh.access_token),
                'access': str(refresh.access_token),
                'refresh': str(refresh),
                'user': user_data,
                'tenant': {
                    'id': tenant.id,
                    'name': tenant.name,
                    'slug': tenant.slug,
                },
                'store': {
                    'id': default_store.id,
                    'name': default_store.name,
                    'short_code': default_store.short_code,
                    'store_type': default_store.store_type,
                    'business_profile': default_store.business_profile,
                },
                'admin_role_type': 'STORE_ADMIN',
                'workspace_login_url': f'{site_url}/billing?tenant={tenant.slug}',
                'download_url': f'{site_url}/download',
                'download_links': {
                    'windows_exe': cfg.download_windows_url or '',
                    'linux_appimage': cfg.download_linux_url or '',
                    'linux_deb': cfg.download_linux_deb_url or '',
                    'android_store': cfg.download_android_store_url or '',
                },
                'welcome_email_sent': bool(email_sent),
                'subscription': {
                    'status': sub.status,
                    'plan_code': plan.code,
                    'plan_name': plan.name,
                    'max_counters': int(getattr(plan, 'max_counters', 5) or 5),
                    'trial_days': trial_days,
                    'trial_ends_at': sub.trial_ends_at.isoformat() if sub.trial_ends_at else None,
                    'verification_paid': verification_paid,
                },
            },
            status=status.HTTP_201_CREATED,
        )


class PublicTrialVerifyInitiateView(APIView):
    """
    Validate full business registration + anti-abuse checks (no ₹1 charge required).
    POST /api/saas/signup/verify-init/
    """
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        import re
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError as DjangoValidationError
        from saas.anti_abuse import check_trial_eligibility

        data = request.data if isinstance(request.data, dict) else {}
        business_name = str(data.get('business_name') or '').strip()
        owner_name = str(data.get('owner_name') or '').strip()
        email = str(data.get('email') or '').strip().lower()
        raw_phone = re.sub(r'\D', '', str(data.get('phone') or ''))
        if raw_phone.startswith('91') and len(raw_phone) == 12:
            raw_phone = raw_phone[2:]
        phone = raw_phone[-10:] if len(raw_phone) >= 10 else raw_phone
        gstin = str(data.get('gstin') or '').strip().upper()
        city = str(data.get('city') or '').strip()
        state = str(data.get('state') or '').strip()
        device_id = str(data.get('device_id') or request.META.get('HTTP_X_EXIDASH_DEVICE') or '').strip()
        client_ip = get_trusted_client_ip(request) or ''

        if not business_name or len(business_name) < 2:
            return Response({'error': 'Business name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not owner_name or len(owner_name) < 2:
            return Response({'error': 'Owner full name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not city or not state:
            return Response({'error': 'City and State are required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            validate_email(email)
        except DjangoValidationError:
            return Response({'error': 'Please enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(phone) != 10:
            return Response({'error': 'Please enter a valid 10-digit mobile number.'}, status=status.HTTP_400_BAD_REQUEST)
        if User.objects.filter(email__iexact=email).exists():
            return Response({'error': 'An account with this email already exists. Please sign in.'}, status=status.HTTP_400_BAD_REQUEST)
        if User.objects.filter(phone=phone).exists():
            return Response({'error': 'An account with this mobile number already exists. Please sign in.'}, status=status.HTTP_400_BAD_REQUEST)

        email_tok = str(data.get('email_verification_token') or '').strip()
        if not _verify_email_token(email_tok, email):
            return Response(
                {'error': 'Please verify your email address with the 6-digit OTP first.', 'code': 'EMAIL_VERIFICATION_REQUIRED'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ok, err, code, _ = check_trial_eligibility(email=email, phone=phone, gstin=gstin, device_id=device_id, ip=client_ip)
        if not ok:
            return Response({'error': err, 'code': code}, status=status.HTTP_403_FORBIDDEN if code == 'TRIAL_ALREADY_USED' else status.HTTP_400_BAD_REQUEST)

        return Response({'verification_required': False, 'amount_inr': 0})


class PlatformPurgeQueueView(APIView):
    """View Day-165 warnings, Day-180 purge candidates, audit logs, and run cycle (Platform Owner only)."""
    permission_classes = [IsPlatformOwner]

    def get(self, request):
        from saas.lifecycle import find_inactive_candidates, PURGE_AFTER_DAYS, WARN_BEFORE_DAYS
        from saas.models import TenantPurgeLog

        warnings, purges = find_inactive_candidates()
        logs = TenantPurgeLog.objects.all()[:50]
        return Response({
            'purge_after_days': PURGE_AFTER_DAYS,
            'warn_before_days': WARN_BEFORE_DAYS,
            'warnings': [
                {'tenant_id': s.tenant_id, 'tenant_name': s.tenant.name, 'slug': s.tenant.slug, 'plan': s.plan.name, 'days_unpaid': d}
                for s, d in warnings
            ],
            'purge_candidates': [
                {'tenant_id': s.tenant_id, 'tenant_name': s.tenant.name, 'slug': s.tenant.slug, 'plan': s.plan.name, 'days_unpaid': d}
                for s, d in purges
            ],
            'purge_logs': [
                {
                    'id': l.id,
                    'tenant_slug': l.tenant_slug,
                    'tenant_name': l.tenant_name,
                    'plan_code': l.plan_code,
                    'reason': l.reason,
                    'counts': l.counts_json,
                    'purged_at': l.purged_at.isoformat(),
                }
                for l in logs
            ],
        })

    def post(self, request):
        from saas.lifecycle import run_inactive_purge_cycle
        dry_run = bool(request.data.get('dry_run', True))
        return Response(run_inactive_purge_cycle(dry_run=dry_run, send_email=not dry_run))


def _signup_email_cache_key(email):
    import hashlib
    return 'signup_email_otp:' + hashlib.sha256(email.strip().lower().encode('utf-8')).hexdigest()


def _sign_email_token(email):
    from django.core.signing import TimestampSigner
    return TimestampSigner(salt='exidash-signup-email').sign(email.strip().lower())


def _verify_email_token(token, email, max_age=1800):
    from django.core.signing import TimestampSigner, BadSignature, SignatureExpired
    if not token or not email:
        return False
    try:
        signed_email = TimestampSigner(salt='exidash-signup-email').unsign(token, max_age=max_age)
        return signed_email.strip().lower() == email.strip().lower()
    except (BadSignature, SignatureExpired):
        return False


class PublicSignupSendEmailOtpView(APIView):
    """Send 6-digit email verification OTP prior to ₹1 trial verification & signup."""
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get_throttles(self):
        from rest_framework.throttling import ScopedRateThrottle
        self.throttle_scope = 'auth'
        return [ScopedRateThrottle()]

    def post(self, request):
        import secrets
        from django.core.cache import cache
        from django.core.mail import send_mail
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError as DjangoValidationError
        from saas.anti_abuse import DISPOSABLE_EMAIL_DOMAINS, normalize_email_for_trial

        email = str(request.data.get('email') or '').strip().lower()
        try:
            validate_email(email)
        except DjangoValidationError:
            return Response({'error': 'Please enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)

        _, domain = normalize_email_for_trial(email)
        if not domain or domain in DISPOSABLE_EMAIL_DOMAINS:
            return Response({'error': 'Disposable email addresses are not allowed.'}, status=status.HTTP_400_BAD_REQUEST)

        if User.objects.filter(email__iexact=email).exists():
            return Response({'error': 'An account with this email already exists. Please sign in.'}, status=status.HTTP_400_BAD_REQUEST)

        otp = f'{secrets.randbelow(900000) + 100000}'
        cache_key = _signup_email_cache_key(email)
        cache.set(cache_key, {'otp': otp, 'attempts': 0}, timeout=600)

        email_backend = (getattr(django_settings, 'EMAIL_BACKEND', '') or '').lower()
        smtp_ready = 'smtp' in email_backend and bool((getattr(django_settings, 'EMAIL_HOST_USER', '') or '').strip())
        sent = False
        if smtp_ready:
            from_email = (getattr(django_settings, 'DEFAULT_FROM_EMAIL', '') or getattr(django_settings, 'EMAIL_HOST_USER', '') or 'noreply@exidash.com').strip()
            try:
                send_mail(
                    'FinovaPOS — Your email verification code',
                    f'Your FinovaPOS verification code is: {otp}\n\nThis code expires in 10 minutes. Do not share it with anyone.',
                    from_email,
                    [email],
                    fail_silently=False,
                )
                sent = True
            except Exception:
                sent = False

        if not sent and not django_settings.DEBUG:
            return Response(
                {'error': 'Email verification is temporarily unavailable. Please try again shortly or contact Support.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        payload = {
            'sent': True,
            'delivery_mode': 'smtp' if sent else 'debug',
            'expires_in_seconds': 600,
            'message': 'Verification code sent to your email address.' if sent else 'Local dev mode (SMTP not configured): use the code below to verify.',
        }
        if not sent and django_settings.DEBUG:
            payload['debug_otp'] = otp
        return Response(payload)


class PublicSignupVerifyEmailOtpView(APIView):
    """Verify 6-digit signup email OTP and return a short-lived signed verification token."""
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get_throttles(self):
        from rest_framework.throttling import ScopedRateThrottle
        self.throttle_scope = 'auth'
        return [ScopedRateThrottle()]

    def post(self, request):
        from django.core.cache import cache
        import hmac

        email = str(request.data.get('email') or '').strip().lower()
        otp = str(request.data.get('otp') or '').strip()
        if not email or len(otp) != 6 or not otp.isdigit():
            return Response({'error': 'Enter your email and the 6-digit verification code.'}, status=status.HTTP_400_BAD_REQUEST)

        cache_key = _signup_email_cache_key(email)
        rec = cache.get(cache_key)
        if not rec:
            return Response({'error': 'Verification code expired or not requested. Please send a new code.'}, status=status.HTTP_400_BAD_REQUEST)

        attempts = int(rec.get('attempts', 0))
        if attempts >= 5:
            cache.delete(cache_key)
            return Response({'error': 'Too many incorrect attempts. Please request a new code.'}, status=status.HTTP_429_TOO_MANY_REQUESTS)

        if not hmac.compare_digest(str(rec.get('otp') or ''), otp):
            rec['attempts'] = attempts + 1
            cache.set(cache_key, rec, timeout=600)
            return Response({'error': 'Incorrect verification code. Please try again.'}, status=status.HTTP_400_BAD_REQUEST)

        cache.delete(cache_key)
        token = _sign_email_token(email)
        return Response({
            'verified': True,
            'email': email,
            'email_verification_token': token,
        })


class PublicAppVersionView(APIView):
    """Public latest version & store download metadata for Windows, Linux & Android apps."""
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        cfg = PlatformWebsiteConfig.get_solo()
        ver = cfg.desktop_app_version or '1.0.1'
        return Response({
            'windows': {'latest_version': ver, 'min_version': '1.0.0', 'force_update': False, 'store_url': cfg.download_windows_url or ''},
            'linux': {'latest_version': ver, 'min_version': '1.0.0', 'force_update': False, 'appimage_url': cfg.download_linux_url or '', 'deb_url': cfg.download_linux_deb_url or ''},
            'android_store': {'latest_version': '1.1.1', 'min_version': '1.0.0', 'force_update': False, 'store_url': cfg.download_android_store_url or ''},
        })


GOOGLE_PLAY_PRODUCT_MAP = {
    'exidash_offline_pos_monthly': ('OFFLINE_POS', 'MONTHLY'),
    'exidash_offline_pos_yearly': ('OFFLINE_POS', 'YEARLY'),
}


class GooglePlayBillingVerifyView(APIView):
    """
    Verify an Android Google Play Billing subscription purchaseToken server-side and unlock
    the mapped ExiDash plan entitlement. Fails closed (503) if Play Developer API credentials
    are not yet configured in backend/.env.
    POST /api/saas/billing/google-play/verify/
    """
    permission_classes = [IsManagerOrAdmin]

    def post(self, request):
        import os
        if not _is_tenant_owner_user(request.user):
            return Response({'error': 'Only Tenant Admins or Owners can activate subscriptions.'}, status=status.HTTP_403_FORBIDDEN)

        product_id = str(request.data.get('product_id') or '').strip().lower()
        purchase_token = str(request.data.get('purchase_token') or '').strip()
        # Lock package name strictly to ExiDash official package (never trust client-supplied package_name)
        package_name = 'com.exidash.business'

        if product_id not in GOOGLE_PLAY_PRODUCT_MAP or not purchase_token:
            return Response({'error': 'Valid Google Play product_id and purchase_token are required.'}, status=status.HTTP_400_BAD_REQUEST)

        sa_json = (os.environ.get('GOOGLE_PLAY_SERVICE_ACCOUNT_JSON') or '').strip()
        if not sa_json:
            return Response(
                {
                    'error': 'Google Play Billing verification is currently unavailable. Please contact Support.',
                    'code': 'PLAY_BILLING_NOT_CONFIGURED',
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        plan_code, billing_cycle = GOOGLE_PLAY_PRODUCT_MAP[product_id]
        ensure_default_plans()
        plan = SubscriptionPlan.objects.filter(code=plan_code, is_active=True).first()
        tid = _resolve_request_tenant_id(request)
        if not plan or not tid:
            return Response({'error': 'Plan or tenant workspace not found.'}, status=status.HTTP_404_NOT_FOUND)

        token_ref = purchase_token[:120]
        existing_inv = TenantInvoice.objects.filter(gateway_payment_id=token_ref).first()
        if existing_inv:
            if existing_inv.tenant_id != tid:
                return Response(
                    {'error': 'This Google Play purchase has already been claimed by another workspace.', 'code': 'PURCHASE_TOKEN_ALREADY_CLAIMED'},
                    status=status.HTTP_409_CONFLICT,
                )
            sub = get_tenant_subscription(tid, auto_create=True)
            return Response({
                'success': True,
                'already_processed': True,
                'plan_code': sub.plan.code,
                'plan_name': sub.plan.name,
                'status': sub.status,
                'current_period_end': sub.current_period_end.isoformat() if sub.current_period_end else None,
                'invoice_number': existing_inv.invoice_number,
            })

        try:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build
            import json as _json

            info = _json.loads(sa_json) if sa_json.startswith('{') else _json.load(open(sa_json))
            creds = service_account.Credentials.from_service_account_info(
                info, scopes=['https://www.googleapis.com/auth/androidpublisher']
            )
            svc = build('androidpublisher', 'v3', credentials=creds, cache_discovery=False)
            res = svc.purchases().subscriptions().get(
                packageName=package_name, subscriptionId=product_id, token=purchase_token
            ).execute()
            expiry_ms = int(res.get('expiryTimeMillis') or 0)
            payment_state = res.get('paymentState')
            if payment_state is not None and int(payment_state) != 1:
                return Response({'error': 'Google Play subscription payment is not confirmed/received.'}, status=status.HTTP_400_BAD_REQUEST)
            if not expiry_ms or expiry_ms <= int(timezone.now().timestamp() * 1000):
                return Response({'error': 'Google Play subscription is expired or invalid.'}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            return Response({'error': f'Google Play verification failed: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)

        from datetime import datetime, timezone as dt_tz
        period_end = datetime.fromtimestamp(expiry_ms / 1000.0, tz=dt_tz.utc)
        with transaction.atomic():
            existing_locked = TenantInvoice.objects.select_for_update().filter(gateway_payment_id=token_ref).first()
            if existing_locked:
                if existing_locked.tenant_id != tid:
                    return Response({'error': 'Purchase token already claimed by another workspace.'}, status=status.HTTP_409_CONFLICT)
                sub = get_tenant_subscription(tid, auto_create=True)
                return Response({
                    'success': True,
                    'already_processed': True,
                    'plan_code': sub.plan.code,
                    'plan_name': sub.plan.name,
                    'status': sub.status,
                    'current_period_end': sub.current_period_end.isoformat() if sub.current_period_end else None,
                    'invoice_number': existing_locked.invoice_number,
                })

            sub = get_tenant_subscription(tid, auto_create=True)
            sub.plan = plan
            sub.billing_cycle = billing_cycle
            sub.status = 'ACTIVE'
            sub.current_period_end = period_end
            sub.save(update_fields=['plan', 'billing_cycle', 'status', 'current_period_end', 'updated_at'])

            amount, currency = get_plan_price_for_currency(plan, billing_cycle, 'INR')
            inv = TenantInvoice.objects.create(
                tenant=sub.tenant,
                subscription=sub,
                plan=plan,
                billing_cycle=billing_cycle,
                gateway='MANUAL',
                gateway_payment_id=token_ref,
                payment_ref=f'PLAY:{product_id}',
                invoice_number=generate_invoice_number('EXI-GP'),
                amount=amount,
                currency=currency,
                status='PAID',
                period_start=timezone.localdate(),
                period_end=timezone.localtime(period_end).date(),
                paid_at=timezone.now(),
                notes=f'Verified Google Play Billing subscription ({product_id})',
            )
        return Response({
            'success': True,
            'plan_code': plan.code,
            'plan_name': plan.name,
            'status': sub.status,
            'current_period_end': period_end.isoformat(),
            'invoice_number': inv.invoice_number,
        })


class PlatformVerificationsView(APIView):
    """Live SaaS MRR/ARR revenue & TrialClaim anti-abuse summary (Platform Owner only)."""
    permission_classes = [IsPlatformOwner]

    def get(self, request):
        from saas.models import TrialClaim

        subs = TenantSubscription.objects.select_related('tenant', 'plan').all().order_by('-started_at')
        verifications = []
        total_verif_inr = Decimal('0.00')
        mrr_inr = Decimal('0.00')
        active_paid = 0
        trial_count = 0

        for s in subs:
            if s.trial_verification_paid:
                amt = Decimal(str(s.trial_verification_amount or 0))
                total_verif_inr += amt
                verifications.append({
                    'id': s.id,
                    'tenant_id': s.tenant_id,
                    'tenant_name': s.tenant.name,
                    'tenant_slug': s.tenant.slug,
                    'owner_name': s.tenant.owner_name or '',
                    'owner_email': s.tenant.owner_email or '',
                    'owner_phone': s.tenant.owner_phone or '',
                    'plan_name': s.plan.name if s.plan else '',
                    'payment_id': s.trial_verification_payment_id or '',
                    'amount_inr': float(amt),
                    'status': s.status,
                    'created_at': s.started_at.isoformat() if s.started_at else None,
                })
            if s.tenant.is_active and s.tenant.slug != 'default':
                if s.status == 'ACTIVE' and s.plan:
                    active_paid += 1
                    if s.billing_cycle == 'YEARLY':
                        mrr_inr += Decimal(str(s.plan.price_yearly or 0)) / Decimal('12')
                    else:
                        mrr_inr += Decimal(str(s.plan.price_monthly or 0))
                elif s.status == 'TRIAL':
                    trial_count += 1

        return Response({
            'summary': {
                'mrr_inr': round(float(mrr_inr), 2),
                'arr_inr': round(float(mrr_inr * Decimal('12')), 2),
                'active_paid_count': active_paid,
                'trial_count': trial_count,
                'total_verifications_count': len(verifications),
                'total_verification_collected_inr': float(total_verif_inr),
                'total_trial_claims': TrialClaim.objects.count(),
            },
            'verifications': verifications,
        })
