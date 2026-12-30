from datetime import timedelta
from decimal import Decimal
from django.db.models import Q
from django.utils import timezone


INTERNAL_STAFF_ROLES = (
    'ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER',
    'PICKER_PACKER', 'ACCOUNTANT', 'CATALOG_MANAGER', 'EMPLOYEE', 'CASHIER',
)

LEGACY_PLAN_CODES = ('STARTER_POS', 'ONLINE_LAUNCH', 'DUAL_CHANNEL', 'ENTERPRISE_CHAIN')

PLAN_SEEDS = [
    {
        'code': 'OFFLINE_POS',
        'name': 'Retail POS',
        'tagline': 'Single retail location — Grocery, Supermarket, Apparel & Pharmacy (optional bin tracking)',
        'description': 'Built for single-location retailers including grocery, supermarkets, apparel, pharmacy, and electronics. Rack and bin tracking is optional. Includes ExiDash Desktop (Windows & Linux) and the Store Operations App.',
        'badge_text': 'Single Location',
        'is_featured': False,
        'is_lifetime': False,
        'features_list': [
            '1 Store Administration Console (In-Store POS)',
            'Supports grocery, supermarket, apparel, pharmacy & electronics',
            'Optional rack & bin location tracking (toggle ON or OFF)',
            'Desktop App (Windows & Linux) with offline queue',
            'Store Operations App (Android) — receiving, scanning & stock',
            'Weight-based billing, carry bags, 58/80mm thermal receipts & UPI QR',
            'Credit accounts, suppliers, expiry tracking, labels & GST reports',
            'Unlimited team, cashier & manager accounts',
        ],
        'price_monthly': Decimal('499.00'),
        'price_yearly': Decimal('4999.00'),
        'price_onetime': Decimal('0.00'),
        'price_monthly_usd': Decimal('7.00'),
        'price_yearly_usd': Decimal('69.00'),
        'price_onetime_usd': Decimal('0.00'),
        'trial_days': 30,
        'max_super_stores': 1,
        'max_dark_stores': 0,
        'max_mega_stores': 0,
        'max_staff': -1,
        'allow_pos': True,
        'allow_online': False,
        'allow_mega_hub': False,
        'allow_multi_branch': False,
        'allow_hq_panel': False,
        'allow_whatsapp_api': True,
        'allow_loyalty': True,
        'allow_gs1_api': True,
        'is_active': True,
        'is_public': True,
        'sort_order': 1,
    },
    {
        'code': 'ONLINE_SINGLE',
        'name': 'Commerce & Delivery',
        'tagline': 'Single fulfillment center — mandatory bins, Customer & Rider Apps',
        'description': 'Built for a single hyperlocal delivery location. Rack and bin tracking is mandatory for accurate fulfillment. Includes Admin Console, Store Operations App, Customer Ordering App, and Rider Delivery App.',
        'badge_text': 'Single Location',
        'is_featured': False,
        'is_lifetime': False,
        'features_list': [
            '1 Fulfillment Center Console (Digital Commerce)',
            'Mandatory rack & bin tracking for pick-and-pack accuracy',
            'Customer Ordering App (Android) with zone validation',
            'Rider Delivery App (Android) with COD settlements',
            'Store Operations App (Android) — GRN & fulfillment',
            'Geofenced polygon/radius zones & staging racks',
            'Packaged-SKU inventory, expiry, suppliers & GST reports',
            'Unlimited staff, fulfillment & rider accounts',
        ],
        'price_monthly': Decimal('499.00'),
        'price_yearly': Decimal('4999.00'),
        'price_onetime': Decimal('0.00'),
        'price_monthly_usd': Decimal('7.00'),
        'price_yearly_usd': Decimal('69.00'),
        'price_onetime_usd': Decimal('0.00'),
        'trial_days': 30,
        'max_super_stores': 0,
        'max_dark_stores': 1,
        'max_mega_stores': 0,
        'max_staff': -1,
        'allow_pos': False,
        'allow_online': True,
        'allow_mega_hub': False,
        'allow_multi_branch': False,
        'allow_hq_panel': False,
        'allow_whatsapp_api': True,
        'allow_loyalty': False,
        'allow_gs1_api': True,
        'is_active': False,
        'is_public': False,
        'sort_order': 2,
    },
    {
        'code': 'OFFLINE_MULTI',
        'name': 'Retail Multi-Location',
        'tagline': '3-Tier Architecture: HQ Console, Unlimited Central Hubs & Unlimited Retail Branches',
        'description': 'Enterprise multi-location retail platform for in-store operations. Create unlimited Central Hubs from HQ, link retail POS branches under each hub, and govern purchasing, pricing, transfers, and reverse returns.',
        'badge_text': '3-Tier Console',
        'is_featured': True,
        'is_lifetime': False,
        'features_list': [
            '3 Consoles: HQ Console, Central Hub & Branch POS',
            'Desktop App (Windows & Linux) with offline queue per branch',
            'Store Operations App (Android — role-scoped)',
            'Unlimited Central Hubs & Unlimited Retail Branches',
            'Link each retail branch to a parent Central Hub',
            'Central vendor PO/GRN, price governance & box transfers',
            'Reverse returns, consolidated HQ analytics & P&L',
            'Unlimited team accounts across all locations',
        ],
        'price_monthly': Decimal('2999.00'),
        'price_yearly': Decimal('29999.00'),
        'price_onetime': Decimal('0.00'),
        'price_monthly_usd': Decimal('39.00'),
        'price_yearly_usd': Decimal('389.00'),
        'price_onetime_usd': Decimal('0.00'),
        'trial_days': 30,
        'max_super_stores': -1,
        'max_dark_stores': 0,
        'max_mega_stores': -1,
        'max_staff': -1,
        'allow_pos': True,
        'allow_online': False,
        'allow_mega_hub': True,
        'allow_multi_branch': True,
        'allow_hq_panel': True,
        'allow_whatsapp_api': True,
        'allow_loyalty': True,
        'allow_gs1_api': True,
        'is_active': False,
        'is_public': False,
        'sort_order': 3,
    },
    {
        'code': 'ONLINE_MULTI',
        'name': 'Commerce Multi-Location',
        'tagline': '3-Tier Architecture: HQ Console, Unlimited Central Hubs & Unlimited Fulfillment Centers',
        'description': 'Enterprise multi-location fulfillment platform for hyperlocal commerce. Create unlimited Central Hubs from HQ, link fulfillment centers with mandatory bins, and govern inventory, transfers, fleets, and analytics.',
        'badge_text': '3-Tier Console',
        'is_featured': False,
        'is_lifetime': False,
        'features_list': [
            '3 Consoles: HQ Console, Central Hub & Fulfillment Center',
            'Customer Ordering App (routes to nearest center)',
            'Rider Delivery App (Android) — fleet & COD ledger',
            'Store Operations App (Android) — Hub GRN & fulfillment',
            'Unlimited Central Hubs & Unlimited Fulfillment Centers',
            'Central vendor PO/GRN, box transfers & reverse returns',
            'Consolidated HQ analytics & COD settlement reports',
            'Unlimited staff, fulfillment & rider accounts',
        ],
        'price_monthly': Decimal('2999.00'),
        'price_yearly': Decimal('29999.00'),
        'price_onetime': Decimal('0.00'),
        'price_monthly_usd': Decimal('39.00'),
        'price_yearly_usd': Decimal('389.00'),
        'price_onetime_usd': Decimal('0.00'),
        'trial_days': 30,
        'max_super_stores': 0,
        'max_dark_stores': -1,
        'max_mega_stores': -1,
        'max_staff': -1,
        'allow_pos': False,
        'allow_online': True,
        'allow_mega_hub': True,
        'allow_multi_branch': True,
        'allow_hq_panel': True,
        'allow_whatsapp_api': True,
        'allow_loyalty': False,
        'allow_gs1_api': True,
        'is_active': False,
        'is_public': False,
        'sort_order': 4,
    },
    {
        'code': 'LIFETIME',
        'name': 'Lifetime Software License',
        'tagline': 'One-time outright purchase — own the full platform with zero subscription',
        'description': 'Buy ExiDash once and run forever with no recurring monthly or yearly subscription fees. Unlocks the complete 3-tier system across both Offline POS & Online Delivery with unlimited Mega Hubs, Super Stores, Dark Stores & staff.',
        'badge_text': 'One-Time Purchase',
        'is_featured': False,
        'is_lifetime': True,
        'features_list': [
            'Direct software ownership — NO recurring subscription',
            'ALL 3 Admin Panels: HQ + Mega Hubs + Branches',
            'Desktop POS App (Windows / offline SQLite queue)',
            'Store Management App (Android — all store types)',
            'Customer Ordering App + Rider Delivery App (Android)',
            'Unlimited Mega Hubs, Super Stores & Dark Stores',
            'Both Offline POS & Online Delivery channels included',
            'Unlimited staff & zero expiry lockouts forever',
        ],
        'price_monthly': Decimal('0.00'),
        'price_yearly': Decimal('0.00'),
        'price_onetime': Decimal('189999.00'),
        'price_monthly_usd': Decimal('0.00'),
        'price_yearly_usd': Decimal('0.00'),
        'price_onetime_usd': Decimal('2299.00'),
        'trial_days': 0,
        'max_super_stores': -1,
        'max_dark_stores': -1,
        'max_mega_stores': -1,
        'max_staff': -1,
        'allow_pos': True,
        'allow_online': True,
        'allow_mega_hub': True,
        'allow_multi_branch': True,
        'allow_hq_panel': True,
        'allow_whatsapp_api': True,
        'allow_loyalty': True,
        'allow_gs1_api': True,
        'is_active': False,
        'is_public': False,
        'sort_order': 99,
    },
]


def ensure_default_plans():
    from saas.models import SubscriptionPlan
    plans = {}
    for seed in PLAN_SEEDS:
        plan, _ = SubscriptionPlan.objects.get_or_create(
            code=seed['code'],
            defaults=seed,
        )
        plans[plan.code] = plan
    return plans


def get_tenant_subscription(tenant_id, *, auto_create=True):
    """Return TenantSubscription for tenant_id (creating a clean default if missing)."""
    if not tenant_id:
        return None
    from saas.models import TenantSubscription
    from warehouse.models import Tenant

    sub = TenantSubscription.objects.select_related('plan', 'tenant').filter(tenant_id=tenant_id).first()
    if sub or not auto_create:
        return sub

    tenant = Tenant.objects.filter(id=tenant_id).first()
    if not tenant:
        return None

    plans = ensure_default_plans()
    if tenant.slug == 'default':
        plan = plans.get('ONLINE_MULTI') or next(iter(plans.values()))
        sub_status = 'ACTIVE'
        billing_cycle = 'YEARLY'
        period_end = timezone.now() + timedelta(days=3650)
        trial_end = None
    else:
        plan_code = tenant.license_plan if tenant.license_plan in plans and tenant.license_plan != 'LIFETIME' else 'OFFLINE_POS'
        plan = plans.get(plan_code) or plans.get('OFFLINE_POS')
        sub_status = 'TRIAL'
        billing_cycle = 'MONTHLY'
        trial_days = int(plan.trial_days or 30)
        trial_end = timezone.now() + timedelta(days=trial_days)
        period_end = trial_end

    sub, _ = TenantSubscription.objects.get_or_create(
        tenant=tenant,
        defaults={
            'plan': plan,
            'status': sub_status,
            'billing_cycle': billing_cycle,
            'trial_ends_at': trial_end,
            'current_period_end': period_end,
        },
    )
    return TenantSubscription.objects.select_related('plan', 'tenant').get(pk=sub.pk)


def get_tenant_usage(tenant_id, *, exclude_store_id=None):
    """Live count of active facilities and staff for a tenant."""
    if not tenant_id:
        return {
            'super_stores': 0,
            'dark_stores': 0,
            'mega_stores': 0,
            'total_stores': 0,
            'active_staff': 0,
        }
    from warehouse.models import Store
    from users.models import User

    stores_qs = Store.objects.filter(tenant_id=tenant_id, is_active=True)
    if exclude_store_id:
        stores_qs = stores_qs.exclude(id=exclude_store_id)
    super_stores = stores_qs.filter(store_type__in=('SUPER_STORE', 'RETAIL_STORE')).count()
    dark_stores = stores_qs.filter(store_type='DARK_STORE').count()
    mega_stores = stores_qs.filter(store_type='MEGA_STORE').count()
    active_staff = User.objects.filter(
        is_active=True,
        role__in=INTERNAL_STAFF_ROLES,
    ).filter(
        Q(tenant_id=tenant_id) | Q(store__tenant_id=tenant_id) | Q(registered_stores__tenant_id=tenant_id)
    ).distinct().count()

    return {
        'super_stores': super_stores,
        'dark_stores': dark_stores,
        'mega_stores': mega_stores,
        'total_stores': super_stores + dark_stores + mega_stores,
        'active_staff': active_staff,
    }


def compute_subscription_timing(sub):
    """Consistent expiry and days-left calculation (LIFETIME never expires)."""
    is_suspended = bool(not sub.tenant.is_active or sub.status == 'SUSPENDED')
    is_lifetime = bool(sub.status == 'LIFETIME' or sub.billing_cycle == 'LIFETIME' or getattr(sub.plan, 'is_lifetime', False))
    if is_lifetime:
        return {
            'end_dt': None,
            'days_left': None,
            'is_lifetime': True,
            'is_expired': False,
            'is_suspended': is_suspended,
            'is_locked': is_suspended,
            'is_expiring_soon': False,
        }

    now = timezone.now()
    today = timezone.localdate()
    end_dt = sub.trial_ends_at if (sub.status == 'TRIAL' and sub.trial_ends_at) else sub.current_period_end
    days_left = (timezone.localtime(end_dt).date() - today).days if end_dt else None
    is_expired = bool(end_dt and end_dt < now)
    is_locked = bool(is_suspended or is_expired)
    is_expiring_soon = bool(not is_locked and days_left is not None and days_left <= 7)
    return {
        'end_dt': end_dt,
        'days_left': days_left,
        'is_lifetime': False,
        'is_expired': is_expired,
        'is_suspended': is_suspended,
        'is_locked': is_locked,
        'is_expiring_soon': is_expiring_soon,
    }


def serialize_subscription_summary(tenant_id):
    """Compact plan/entitlement dict for /auth/me/ & login payloads."""
    sub = get_tenant_subscription(tenant_id, auto_create=True)
    if not sub:
        return None
    p = sub.plan
    timing = compute_subscription_timing(sub)
    return {
        'plan_code': p.code,
        'plan_name': p.name,
        'status': sub.status,
        'billing_cycle': sub.billing_cycle,
        'preferred_currency': sub.preferred_currency or 'INR',
        'is_lifetime': timing['is_lifetime'],
        'price_monthly': float(p.price_monthly),
        'price_yearly': float(p.price_yearly),
        'price_onetime': float(p.price_onetime or 0),
        'price_monthly_usd': float(p.price_monthly_usd or 0),
        'price_yearly_usd': float(p.price_yearly_usd or 0),
        'price_onetime_usd': float(p.price_onetime_usd or 0),
        'trial_days': int(p.trial_days or 0),
        'trial_ends_at': sub.trial_ends_at.isoformat() if sub.trial_ends_at else None,
        'current_period_end': sub.current_period_end.isoformat() if sub.current_period_end else None,
        'days_left': timing['days_left'],
        'is_expired': timing['is_expired'],
        'is_suspended': timing['is_suspended'],
        'is_locked': timing['is_locked'],
        'is_expiring_soon': timing['is_expiring_soon'],
        'max_super_stores': p.max_super_stores,
        'max_dark_stores': p.max_dark_stores,
        'max_mega_stores': p.max_mega_stores,
        'max_staff': p.max_staff,
        'allow_pos': p.allow_pos,
        'allow_online': p.allow_online,
        'allow_mega_hub': p.allow_mega_hub,
        'allow_multi_branch': bool(p.allow_multi_branch or p.max_mega_stores != 0),
        'allow_hq_panel': bool(p.allow_hq_panel or p.max_mega_stores != 0),
        'allow_whatsapp_api': p.allow_whatsapp_api,
        'allow_loyalty': p.allow_loyalty,
        'allow_gs1_api': p.allow_gs1_api,
    }


def check_can_create_store(tenant_id, store_type, *, exclude_store_id=None):
    """Check subscription status, expiry, channel entitlement, and facility limit."""
    sub = get_tenant_subscription(tenant_id, auto_create=True)
    if not sub:
        return True, None
    timing = compute_subscription_timing(sub)
    if timing['is_suspended']:
        return False, 'Your workspace is currently suspended. Please contact support to manage stores.'
    if timing['is_expired']:
        return False, 'Your free trial or subscription plan has expired. Please renew in Settings → Plan & billing to create or activate stores.'

    norm_type = 'SUPER_STORE' if store_type == 'RETAIL_STORE' else str(store_type or '').upper()
    p = sub.plan
    usage = get_tenant_usage(tenant_id, exclude_store_id=exclude_store_id)

    if norm_type == 'SUPER_STORE':
        if not p.allow_pos or p.max_super_stores == 0:
            return False, f'Your "{p.name}" plan does not include In-Store Retail POS locations. Upgrade to Retail POS or Retail Multi-Location.'
        if p.max_super_stores > 0 and usage['super_stores'] >= p.max_super_stores:
            return False, f'Retail POS location limit reached ({usage["super_stores"]}/{p.max_super_stores}) on "{p.name}". Upgrade to Retail Multi-Location (₹2,999/mo) for unlimited locations.'
    elif norm_type == 'DARK_STORE':
        if not p.allow_online or p.max_dark_stores == 0:
            return False, f'Your "{p.name}" plan does not include Fulfillment Centers. Upgrade to Commerce & Delivery or Commerce Multi-Location.'
        if p.max_dark_stores > 0 and usage['dark_stores'] >= p.max_dark_stores:
            return False, f'Fulfillment Center limit reached ({usage["dark_stores"]}/{p.max_dark_stores}) on "{p.name}". Upgrade to Commerce Multi-Location (₹2,999/mo) for unlimited locations.'
    elif norm_type == 'MEGA_STORE':
        if not p.allow_mega_hub or p.max_mega_stores == 0:
            return False, f'Your "{p.name}" plan is a single-location plan and does not include Central Hubs or the HQ Console. Upgrade to a Multi-Location plan.'
        if p.max_mega_stores > 0 and usage['mega_stores'] >= p.max_mega_stores:
            return False, f'Mega Hub limit reached ({usage["mega_stores"]}/{p.max_mega_stores}) on "{p.name}".'
    return True, None


def check_can_create_staff(tenant_id, role):
    """Check subscription status and max_staff limit (always unlimited when max_staff=-1)."""
    if str(role or '').upper() not in INTERNAL_STAFF_ROLES:
        return True, None
    sub = get_tenant_subscription(tenant_id, auto_create=True)
    if not sub:
        return True, None
    timing = compute_subscription_timing(sub)
    if timing['is_suspended']:
        return False, 'Your workspace is suspended. Please contact support to add new staff accounts.'
    if timing['is_expired']:
        return False, 'Your trial or subscription plan has expired. Please renew to add new staff accounts.'
    p = sub.plan
    if p.max_staff and p.max_staff > 0:
        usage = get_tenant_usage(tenant_id)
        if usage['active_staff'] >= p.max_staff:
            return False, f'Active staff limit reached ({usage["active_staff"]}/{p.max_staff}) on "{p.name}".'
    return True, None


def check_feature_allowed(tenant_id, feature_key):
    sub = get_tenant_subscription(tenant_id, auto_create=True)
    if not sub:
        return True, None
    timing = compute_subscription_timing(sub)
    if timing['is_locked']:
        return False, 'Subscription is suspended or expired.'
    allowed = bool(getattr(sub.plan, feature_key, False))
    if not allowed:
        return False, f'This feature is not included in your "{sub.plan.name}" plan.'
    return True, None


def get_plan_price_for_currency(plan, billing_cycle='MONTHLY', currency='INR'):
    """Return exact Decimal price for a plan, cycle ('MONTHLY'|'YEARLY'|'LIFETIME'), and currency."""
    cur = 'USD' if str(currency or '').upper() == 'USD' else 'INR'
    if getattr(plan, 'is_lifetime', False) or str(billing_cycle or '').upper() == 'LIFETIME':
        if cur == 'USD':
            usd = Decimal(str(plan.price_onetime_usd or '0.00'))
            if usd > Decimal('0.00'):
                return usd.quantize(Decimal('0.01')), 'USD'
        inr = Decimal(str(plan.price_onetime or '0.00'))
        return inr.quantize(Decimal('0.01')), 'INR'

    cycle = 'YEARLY' if str(billing_cycle or '').upper() == 'YEARLY' else 'MONTHLY'
    if cur == 'USD':
        raw = plan.price_yearly_usd if cycle == 'YEARLY' else plan.price_monthly_usd
        val = Decimal(str(raw or '0.00'))
        if val > Decimal('0.00'):
            return val.quantize(Decimal('0.01')), 'USD'
        inr = plan.price_yearly if cycle == 'YEARLY' else plan.price_monthly
        return Decimal(str(inr or '0.00')).quantize(Decimal('0.01')), 'INR'
    inr = plan.price_yearly if cycle == 'YEARLY' else plan.price_monthly
    return Decimal(str(inr or '0.00')).quantize(Decimal('0.01')), 'INR'
