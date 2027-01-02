import random
import re
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle
from django.core.cache import cache
from django.conf import settings
from .models import User
from core.utils.notifications import send_sms_otp
from rest_framework_simplejwt.tokens import RefreshToken

def normalize_phone_number(phone):
    """
    Strips non-digits and leading +91, 91, or 0, returning uniform 10-digit phone string.
    """
    if not phone:
        return ''
    cleaned = re.sub(r'\D', '', str(phone).strip())
    if cleaned.startswith('91') and len(cleaned) == 12:
        cleaned = cleaned[2:]
    elif cleaned.startswith('0') and len(cleaned) == 11:
        cleaned = cleaned[1:]
    return cleaned

class LoginView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        try:
            raw_phone = request.data.get('phone')
            app_type = request.data.get('app_type', 'CUSTOMER')
            
            phone = normalize_phone_number(raw_phone)
            if not phone:
                return Response({'error': 'Valid 10-digit phone number is required'}, status=status.HTTP_400_BAD_REQUEST)
            
            # Rate limiting — only active in production (when DEBUG is False)
            if not settings.DEBUG:
                rate_limit_key = f"otp_rate_{phone}"
                rate_count = cache.get(rate_limit_key, 0)
                if rate_count >= 5:
                    return Response(
                        {'error': 'Too many OTP requests. Please wait 5 minutes before trying again.'},
                        status=status.HTTP_429_TOO_MANY_REQUESTS
                    )
                cache.set(rate_limit_key, rate_count + 1, timeout=300)
            
            # Single-Store POS: only authorized Store Companion App staff OTP login is permitted
            if app_type != 'STORE':
                return Response(
                    {'error': 'ExiDash Single-Store POS only supports authorized store staff sign-in.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            store_app_roles = ['EMPLOYEE', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER', 'CASHIER', 'MANAGER', 'ADMIN', 'CEO']
            user = User.objects.filter(phone=phone).first()
            if not user or (user.role not in store_app_roles and not user.is_superuser):
                if user and user.role in ('ACCOUNTANT', 'CATALOG_MANAGER'):
                    return Response(
                        {'error': 'Desktop-only role (Accountant / Catalog Manager): please sign in via ExiDash Desktop POS.'},
                        status=status.HTTP_403_FORBIDDEN
                    )
                return Response(
                    {'error': 'No staff account registered with this phone number. Please contact Admin.'},
                    status=status.HTTP_403_FORBIDDEN
                )
            if not user.is_active:
                return Response(
                    {'error': 'This staff account is deactivated. Please contact Admin.'},
                    status=status.HTTP_403_FORBIDDEN
                )
            else:
                existing_user = User.objects.filter(phone=phone).first()
                if existing_user and not existing_user.is_active:
                    return Response(
                        {'error': 'This account is deactivated. Please contact support.'},
                        status=status.HTTP_403_FORBIDDEN
                    )
            
            # In DEBUG mode, fixed OTP 1234 is always cached and simulated
            if settings.DEBUG:
                otp = '1234'
            else:
                otp = str(random.randint(1000, 9999))
            
            cache.set(f"otp_{phone}", otp, timeout=600)  # 10 minutes expiry
            
            # Send SMS (Will print to console in DEBUG mode)
            send_sms_otp(phone, otp)
            
            return Response({'message': 'OTP sent successfully'})
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class VerifyOTPView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        raw_phone = request.data.get('phone')
        otp = request.data.get('otp')
        app_type = request.data.get('app_type', 'CUSTOMER')

        phone = normalize_phone_number(raw_phone)
        if not phone or not otp:
            return Response({'error': 'Valid phone and OTP are required'}, status=status.HTTP_400_BAD_REQUEST)

        otp = str(otp).strip()

        # Single-Store POS: strictly allow Store Companion App staff OTP verification only
        if app_type != 'STORE':
            return Response(
                {'error': 'ExiDash Single-Store POS only supports authorized store staff sign-in.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        store_app_roles = ['EMPLOYEE', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER', 'CASHIER', 'MANAGER', 'ADMIN', 'CEO']
        user = User.objects.filter(phone=phone).first()
        if not user or (user.role not in store_app_roles and not user.is_superuser):
            if user and user.role in ('ACCOUNTANT', 'CATALOG_MANAGER'):
                return Response(
                    {'error': 'Desktop-only role (Accountant / Catalog Manager): please sign in via ExiDash Desktop POS.'},
                    status=status.HTTP_403_FORBIDDEN
                )
            return Response(
                {'error': 'No staff account registered with this phone number. Please contact Admin.'},
                status=status.HTTP_403_FORBIDDEN
            )
        if not user.is_active:
            return Response({'error': 'Your account has been deactivated. Contact Admin.'}, status=status.HTTP_403_FORBIDDEN)

        # Rate limit verify attempts in production only
        if not settings.DEBUG:
            verify_limit_key = f"otp_verify_attempts_{phone}"
            verify_attempts = cache.get(verify_limit_key, 0)
            if verify_attempts >= 5:
                return Response(
                    {'error': 'Too many incorrect attempts. Please request a new OTP.'},
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )

        cached_otp = cache.get(f"otp_{phone}")
        
        # Test OTP '1234' is ONLY valid when DEBUG is True (development mode)
        is_test_otp = settings.DEBUG and (otp == '1234' or otp == '0000')
        
        if is_test_otp or (cached_otp and otp == cached_otp):
            cache.delete(f"otp_{phone}")
            if not settings.DEBUG:
                cache.delete(f"otp_verify_attempts_{phone}")

            user = User.objects.filter(phone=phone).first()
            if not user:
                return Response({'error': 'User not found or registration incomplete.'}, status=status.HTTP_404_NOT_FOUND)
            if not user.is_active:
                return Response({'error': 'Your account has been deactivated. Contact support.'}, status=status.HTTP_403_FORBIDDEN)

            refresh = RefreshToken.for_user(user)
            refresh['role'] = user.role
            refresh['designation'] = user.designation
            session_expires_at = None
            if app_type == 'STORE':
                from .store_pairing_views import apply_store_app_1am_expiry
                access_str, exp_utc = apply_store_app_1am_expiry(refresh)
                session_expires_at = exp_utc.isoformat()
            else:
                access_str = str(refresh.access_token)
            
            from .serializers import UserSerializer
            user_data = UserSerializer(user, context={'request': request}).data
            
            resp_body = {
                'message': 'Login successful',
                'token': access_str,
                'access': access_str,
                'refresh': str(refresh),
                'user': user_data
            }
            if session_expires_at:
                resp_body['session_expires_at'] = session_expires_at
            return Response(resp_body)
            
        if not settings.DEBUG:
            cache.set(verify_limit_key, verify_attempts + 1, timeout=300)
        return Response({'error': 'Invalid OTP'}, status=status.HTTP_400_BAD_REQUEST)


class AdminLoginView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        email_or_phone = (request.data.get('email') or request.data.get('identifier') or request.data.get('phone') or '').strip()
        password = request.data.get('password') or ''
        store_code = (request.data.get('store_code') or '').strip()
        tenant_slug = (request.data.get('tenant_slug') or '').strip().lower()
        platform_only = str(request.data.get('platform_only') or '').strip().lower() in ('true', '1', 'yes')
        platform_slug = str(request.data.get('platform_slug') or '').strip().strip('/')

        if platform_only:
            import hmac
            expected_path = (getattr(settings, 'PLATFORM_CONSOLE_PATH', '') or '').strip().strip('/')
            if not expected_path or not platform_slug or not hmac.compare_digest(platform_slug, expected_path):
                return Response({'error': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if not email_or_phone or not password:
            return Response({'error': 'Email/phone and password are required'}, status=status.HTTP_400_BAD_REQUEST)

        if '@' in email_or_phone:
            user = User.objects.filter(email__iexact=email_or_phone).first()
        else:
            clean_digits = ''.join(ch for ch in email_or_phone if ch.isdigit())
            user = User.objects.filter(phone=email_or_phone).first()
            if not user and len(clean_digits) >= 10:
                user = User.objects.filter(phone__endswith=clean_digits[-10:]).first()

        if not user or not user.check_password(password):
            return Response({'error': 'Invalid credentials. Please check your email/phone and password.'}, status=status.HTTP_401_UNAUTHORIZED)

        if not user.is_active:
            return Response({'error': 'Account is deactivated. Please contact Admin.'}, status=status.HTTP_403_FORBIDDEN)

        is_standalone_platform_owner = bool(user.is_superuser and getattr(user, 'tenant_id', None) is None)
        if platform_only and not is_standalone_platform_owner:
            return Response(
                {'error': 'Access denied. This console is reserved strictly for ExiDash Company Platform Owners.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not platform_only and is_standalone_platform_owner:
            return Response(
                {'error': 'Platform owner accounts cannot sign in through the customer login portal. Please use your private company console URL.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        allowed_roles = [
            'ADMIN', 'MANAGER', 'CEO', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER',
            'ACCOUNTANT', 'CATALOG_MANAGER', 'EMPLOYEE', 'CASHIER',
        ]
        if user.role not in allowed_roles and not user.is_superuser and not user.is_staff:
            return Response({'error': 'Unauthorized: Team & Admin access only.'}, status=status.HTTP_403_FORBIDDEN)

        # Enforce strict workspace isolation when signing in via a branded /login/<tenant-slug> page
        if tenant_slug:
            from warehouse.models import Tenant
            from core.utils.stores import is_global_admin, resolve_user_tenant_id
            branded_tenant = Tenant.objects.filter(slug__iexact=tenant_slug, is_active=True).first()
            if not branded_tenant:
                return Response({'error': 'Workspace not found or inactive.'}, status=status.HTTP_404_NOT_FOUND)
            if not is_global_admin(user) and resolve_user_tenant_id(user) != branded_tenant.id:
                return Response(
                    {'error': f'This account does not belong to {branded_tenant.name}. Please sign in through your own workspace link.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

        matched_store_id = None
        if store_code:
            from warehouse.models import Store
            from core.utils.stores import is_global_admin, resolve_user_tenant_id, user_can_access_store
            st_qs = Store.objects.filter(short_code__iexact=store_code, is_active=True, tenant__is_active=True)
            if not is_global_admin(user):
                utid = resolve_user_tenant_id(user)
                st_qs = st_qs.filter(tenant_id=utid) if utid else Store.objects.none()
            matched_store = st_qs.first()
            if not matched_store:
                return Response(
                    {'error': f'Store code "{store_code}" was not found. Leave it blank or check with your admin.'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if not user_can_access_store(user, matched_store.id):
                return Response(
                    {'error': f'You are not assigned to store "{matched_store.name}" ({matched_store.short_code}).'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            user.store = matched_store
            user.save(update_fields=['store'])
            matched_store_id = matched_store.id

        # Strict Enterprise PC Device-Seat Enforcement for Desktop POS logins
        bound_terminal_data = None
        device_fp = str(request.data.get('device_fingerprint') or request.META.get('HTTP_X_EXIDASH_DEVICE') or '').strip()[:120]
        client_type = str(request.data.get('client') or '').strip().lower()
        target_sid = matched_store_id or getattr(user, 'store_id', None)
        if device_fp and target_sid and not is_standalone_platform_owner:
            from warehouse.models import Store as _LoginStore
            from orders.models import PosTerminal as _LoginTerminal
            from orders.views.terminals import ensure_default_terminal, _next_terminal_codes, sync_store_counters_config
            from saas.entitlements import check_can_create_or_activate_counter
            import re as _re

            st_obj = _LoginStore.objects.filter(id=target_sid, is_active=True).first()
            if st_obj:
                ensure_default_terminal(st_obj)
                u_role = str(getattr(user, 'role', '') or '').upper()
                is_owner_or_mgr = bool(getattr(user, 'is_superuser', False) or u_role in ('ADMIN', 'CEO', 'MANAGER'))
                bound_term = _LoginTerminal.objects.filter(store=st_obj, device_fingerprint=device_fp, is_active=True).first()

                if bound_term:
                    if (
                        bound_term.lock_to_assigned_cashier
                        and bound_term.assigned_cashier_id
                        and bound_term.assigned_cashier_id != user.id
                        and not is_owner_or_mgr
                    ):
                        return Response(
                            {
                                'error': f'Counter "{bound_term.name}" is locked to another assigned operator. Ask your Manager to unlock or switch counters.',
                                'code': 'COUNTER_CASHIER_LOCKED',
                            },
                            status=status.HTTP_403_FORBIDDEN,
                        )
                    bound_term.last_seen_at = timezone.now()
                    bound_term.save(update_fields=['last_seen_at', 'updated_at'])
                else:
                    if is_owner_or_mgr:
                        # Owner / Manager auto-claims a free unbound seat OR allocates a new seat up to plan max_counters
                        free_term = _LoginTerminal.objects.filter(
                            store=st_obj, is_active=True, device_fingerprint=''
                        ).order_by('terminal_id', 'id').first()
                        if free_term:
                            free_term.device_fingerprint = device_fp
                            free_term.last_seen_at = timezone.now()
                            free_term.save(update_fields=['device_fingerprint', 'last_seen_at', 'updated_at'])
                            bound_term = free_term
                        else:
                            ok_cnt, cnt_err = check_can_create_or_activate_counter(st_obj.tenant_id, st_obj.id)
                            if not ok_cnt:
                                return Response(
                                    {
                                        'error': cnt_err or 'All store device seats are currently in use. Unbind an old PC or upgrade your plan.',
                                        'code': 'COUNTER_LIMIT_REACHED',
                                    },
                                    status=status.HTTP_403_FORBIDDEN,
                                )
                            auto_tid, auto_code = _next_terminal_codes(st_obj)
                            num = int(_re.sub(r'\D+', '', auto_tid) or '1')
                            bound_term = _LoginTerminal.objects.create(
                                store=st_obj,
                                terminal_id=auto_tid,
                                code=auto_code,
                                name=f"Counter {num}",
                                register_label=f"Register {num:02d}",
                                device_fingerprint=device_fp,
                                last_seen_at=timezone.now(),
                                is_active=True,
                            )
                            sync_store_counters_config(st_obj)
                    elif client_type == 'desktop_pos' or device_fp:
                        # Staff MUST log in from an Admin-activated store workstation PC
                        st_label = st_obj.pos_display_name or st_obj.name
                        return Response(
                            {
                                'error': (
                                    f'This PC is not activated for {st_label}. '
                                    'Ask your Store Admin for a 1-time 6-digit PC Activation Code '
                                    '(Team & Roles → Active Counters & Devices) and click "Activate Store PC".'
                                ),
                                'code': 'PC_NOT_ACTIVATED',
                            },
                            status=status.HTTP_403_FORBIDDEN,
                        )

                if bound_term:
                    bound_terminal_data = {
                        'terminal_id': bound_term.terminal_id,
                        'name': bound_term.name,
                        'code': bound_term.code,
                    }

        refresh = RefreshToken.for_user(user)
        refresh['role'] = user.role
        refresh['designation'] = user.designation

        from .serializers import UserSerializer
        user_data = UserSerializer(user).data

        return Response({
            'message': 'Login successful',
            'token': str(refresh.access_token),
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'matched_store_id': matched_store_id,
            'terminal': bound_terminal_data,
            'user': user_data
        })


def _get_client_ip(request):
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


class WorkspaceBrandingView(APIView):
    """Public read-only branding metadata for white-label tenant login pages (/login/<slug>)."""
    permission_classes = [AllowAny]

    def get(self, request, slug):
        from warehouse.models import Tenant, Store
        tenant = Tenant.objects.filter(slug__iexact=str(slug or '').strip(), is_active=True).first()
        if not tenant:
            return Response({'error': 'Workspace not found.'}, status=status.HTTP_404_NOT_FOUND)
        first_store_with_logo = (
            Store.objects.filter(tenant_id=tenant.id, is_active=True)
            .exclude(logo='')
            .exclude(logo__isnull=True)
            .first()
        )
        logo_url = ''
        if first_store_with_logo and first_store_with_logo.logo:
            try:
                logo_url = request.build_absolute_uri(first_store_with_logo.logo.url)
            except Exception:
                logo_url = ''
        google_client_id = (getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip()
        support_phone = ''
        if first_store_with_logo and getattr(first_store_with_logo, 'support_phone', ''):
            support_phone = first_store_with_logo.support_phone
        return Response({
            'slug': tenant.slug,
            'name': tenant.name,
            'legal_name': tenant.legal_name or tenant.name,
            'business_type': getattr(tenant, 'business_type', '') or '',
            'city': tenant.city or '',
            'state': tenant.state or '',
            'support_phone': support_phone or getattr(tenant, 'owner_phone', '') or '',
            'primary_color': '#1D4ED8',
            'logo_url': logo_url,
            'google_enabled': bool(google_client_id),
            'google_client_id': google_client_id,
        })


class SetupStatusView(APIView):
    """Public read-only check for fresh-install onboarding state (never leaks user/store secrets)."""
    permission_classes = [AllowAny]

    def get(self, request):
        from django.db.models import Q
        from warehouse.models import Store, Tenant

        needs_bootstrap = not User.objects.filter(Q(is_superuser=True) | Q(role='ADMIN')).exists()
        has_stores = Store.objects.filter(is_active=True).exists()
        expected_key = (getattr(settings, 'EXIDASH_SETUP_LICENSE_KEY', '') or '').strip()
        license_required = bool(expected_key) or (not settings.DEBUG)
        tenant = Tenant.objects.filter(slug='default').only('name', 'onboarding_completed').first()
        tenant_name = ''
        if not needs_bootstrap and tenant and tenant.name and tenant.name.strip().lower() != 'default tenant':
            tenant_name = tenant.name.strip()

        google_client_id = (getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip()
        return Response({
            'platform_name': 'ExiDash',
            'needs_bootstrap': needs_bootstrap,
            'has_stores': has_stores,
            'onboarding_completed': bool(tenant.onboarding_completed) if tenant else False,
            'license_required': license_required,
            'license_configured': bool(expected_key),
            'terms_version': getattr(settings, 'EXIDASH_TERMS_VERSION', '2026.1'),
            'tenant_name': tenant_name,
            'google_enabled': bool(google_client_id),
            'google_client_id': google_client_id,
        })


def _verify_google_id_token(id_token, expected_client_id):
    """Verify Google OAuth2 ID token against one or more allowed OAuth client IDs (Web/Android/Desktop)."""
    import json
    import urllib.parse
    import urllib.request
    allowed = [c.strip() for c in str(expected_client_id or '').split(',') if c.strip()]
    url = 'https://oauth2.googleapis.com/tokeninfo?' + urllib.parse.urlencode({'id_token': id_token})
    req = urllib.request.Request(url, method='GET')
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    aud = str(data.get('aud') or '').strip()
    if aud not in allowed:
        raise ValueError('Google token audience mismatch.')
    email_verified = str(data.get('email_verified') or '').lower() == 'true'
    email = str(data.get('email') or '').strip().lower()
    if not email or not email_verified:
        raise ValueError('Google account email is not verified.')
    return {'email': email, 'name': str(data.get('name') or '').strip()}


class GoogleAuthRegisterView(APIView):
    """
    Unified native app Google Sign-In & Onboarding endpoint (Windows, Linux, Android, Web).
    - Existing user -> returns JWT tokens immediately.
    - New Gmail user (step 1) -> returns {is_new_user: true, google_profile, registration_token}.
    - New Gmail user (step 2, with registration_token + business details) -> creates isolated Tenant + 30-day free trial!
    POST /api/auth/google-register/
    """
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        import re
        from datetime import timedelta
        from django.core.signing import TimestampSigner, BadSignature, SignatureExpired
        from django.db import transaction
        from django.utils import timezone
        from django.utils.text import slugify
        from .serializers import UserSerializer

        action = str(request.data.get('action') or 'auth').strip().lower()
        signer = TimestampSigner(salt='exidash-google-reg')

        if action == 'complete':
            reg_tok = str(request.data.get('registration_token') or '').strip()
            try:
                raw_email = signer.unsign(reg_tok, max_age=1800)
                email = raw_email.strip().lower()
            except (BadSignature, SignatureExpired):
                return Response({'error': 'Google verification expired. Please tap Continue with Google again.'}, status=status.HTTP_400_BAD_REQUEST)

            business_name = str(request.data.get('business_name') or '').strip()
            owner_name = str(request.data.get('owner_name') or '').strip()
            raw_phone = re.sub(r'\D', '', str(request.data.get('phone') or ''))
            if raw_phone.startswith('91') and len(raw_phone) == 12:
                raw_phone = raw_phone[2:]
            phone = raw_phone[-10:] if len(raw_phone) >= 10 else raw_phone
            city = str(request.data.get('city') or '').strip()
            state = str(request.data.get('state') or '').strip()
            gstin = str(request.data.get('gstin') or '').strip().upper()
            business_type = str(request.data.get('business_type') or 'GENERAL_GROCERY').strip()
            plan_code = str(request.data.get('plan_code') or 'OFFLINE_POS').strip().upper()
            billing_cycle = str(request.data.get('billing_cycle') or 'MONTHLY').strip().upper()
            if billing_cycle not in ('MONTHLY', 'YEARLY'):
                billing_cycle = 'MONTHLY'
            device_id = str(request.data.get('device_id') or request.META.get('HTTP_X_EXIDASH_DEVICE') or '').strip()
            client_ip = (request.META.get('HTTP_X_FORWARDED_FOR') or '').split(',')[0].strip() or request.META.get('REMOTE_ADDR') or ''

            if len(business_name) < 2 or len(owner_name) < 2 or not city or not state:
                return Response({'error': 'Business name, owner name, city, and state are required.'}, status=status.HTTP_400_BAD_REQUEST)
            if len(phone) != 10:
                return Response({'error': 'Please enter a valid 10-digit mobile number.'}, status=status.HTTP_400_BAD_REQUEST)
            if User.objects.filter(email__iexact=email).exists() or User.objects.filter(phone=phone).exists():
                return Response({'error': 'An account with this email or mobile number already exists.'}, status=status.HTTP_400_BAD_REQUEST)

            from saas.anti_abuse import check_trial_eligibility
            from saas.entitlements import ensure_default_plans
            from saas.models import PlatformWebsiteConfig, SubscriptionPlan, TenantSubscription, TrialClaim
            from saas.notifications import create_platform_event_notification
            from warehouse.models import Tenant

            ok, err, code, hashes = check_trial_eligibility(email=email, phone=phone, gstin=gstin, device_id=device_id, ip=client_ip)
            if not ok:
                return Response({'error': err, 'code': code}, status=status.HTTP_403_FORBIDDEN if code == 'TRIAL_ALREADY_USED' else status.HTTP_400_BAD_REQUEST)

            ensure_default_plans()
            cfg = PlatformWebsiteConfig.get_solo()
            plan = (
                SubscriptionPlan.objects.filter(code__iexact=plan_code, is_active=True, is_public=True).first()
                or SubscriptionPlan.objects.filter(is_active=True, is_public=True).order_by('sort_order', 'price_monthly').first()
            )
            now = timezone.now()
            trial_days = int(plan.trial_days or cfg.default_trial_days or 30)
            base_slug = slugify(business_name)[:50] or 'store'
            slug = base_slug
            suffix = 1
            while Tenant.objects.filter(slug=slug).exists():
                suffix += 1
                slug = f'{base_slug[:44]}-{suffix}'

            with transaction.atomic():
                tenant = Tenant.objects.create(
                    name=business_name,
                    legal_name=business_name,
                    business_type=business_type,
                    owner_name=owner_name,
                    owner_phone=phone,
                    owner_email=email,
                    gstin=gstin,
                    city=city,
                    state=state,
                    country='India',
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
                    preferred_currency='INR',
                    started_at=now,
                    trial_ends_at=now + timedelta(days=trial_days),
                    current_period_end=now + timedelta(days=trial_days),
                    signup_device_hash=hashes.get('device_hash', ''),
                    last_active_at=now,
                )
                TrialClaim.objects.create(
                    phone_hash=hashes.get('phone_hash', ''),
                    email_hash=hashes.get('email_hash', ''),
                    gstin_hash=hashes.get('gstin_hash', ''),
                    device_hash=hashes.get('device_hash', ''),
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
                    is_superuser=False,
                    tenant=tenant,
                    terms_accepted_version=getattr(settings, 'EXIDASH_TERMS_VERSION', '2026.1'),
                    terms_accepted_at=now,
                    terms_accepted_ip=client_ip or None,
                )
                owner.set_unusable_password()
                owner.save()

            try:
                create_platform_event_notification(
                    tenant=tenant,
                    subscription=sub,
                    notif_type='NEW_SIGNUP',
                    severity='INFO',
                    title=f'New Google trial: {tenant.name} ({city}, {state})',
                    message=f'{owner_name} ({phone}, {email}) · Plan: {plan.name}. Free trial ends {(now + timedelta(days=trial_days)).strftime("%d %b %Y")}.',
                    dedup_key=f'signup:{tenant.id}',
                    days_left_snapshot=trial_days,
                    initial_status='UNREAD',
                    send_email=True,
                )
            except Exception:
                pass

            refresh = RefreshToken.for_user(owner)
            refresh['role'] = owner.role
            return Response({
                'is_new_user': False,
                'created': True,
                'token': str(refresh.access_token),
                'access': str(refresh.access_token),
                'refresh': str(refresh),
                'user': UserSerializer(owner, context={'request': request}).data,
            }, status=status.HTTP_201_CREATED)

        # Default action='auth': verify Google ID token and either sign in or begin Quick Setup
        expected_cid = (getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip()
        if not expected_cid:
            return Response(
                {'error': 'Google Sign-In is not configured on this server (set GOOGLE_OAUTH_CLIENT_ID in backend .env).'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        id_token = str(request.data.get('id_token') or request.data.get('credential') or '').strip()
        if not id_token:
            return Response({'error': 'Google credential token is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            ginfo = _verify_google_id_token(id_token, expected_cid)
        except Exception:
            return Response({'error': 'Invalid or expired Google token.'}, status=status.HTTP_401_UNAUTHORIZED)

        user = User.objects.filter(email__iexact=ginfo['email']).first()
        if user:
            if not user.is_active:
                return Response({'error': 'Account is deactivated.'}, status=status.HTTP_403_FORBIDDEN)
            if user.is_superuser and getattr(user, 'tenant_id', None) is None:
                return Response({'error': 'Platform owner accounts cannot sign in through app onboarding.'}, status=status.HTTP_403_FORBIDDEN)
            refresh = RefreshToken.for_user(user)
            refresh['role'] = user.role
            refresh['designation'] = user.designation
            return Response({
                'is_new_user': False,
                'token': str(refresh.access_token),
                'access': str(refresh.access_token),
                'refresh': str(refresh),
                'user': UserSerializer(user, context={'request': request}).data,
            })

        return Response({
            'is_new_user': True,
            'google_profile': ginfo,
            'registration_token': signer.sign(ginfo['email']),
        })


class DeleteAccountRequestView(APIView):
    """
    Mandatory Google Play Store in-app account deletion request endpoint.
    Records an audit log + alerts platform owner for safe deletion verification.
    POST /api/auth/delete-account-request/
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        reason = str(request.data.get('reason') or '').strip()[:500]
        if user.is_superuser and getattr(user, 'tenant_id', None) is None:
            return Response({'error': 'Platform owner accounts cannot be deleted via self-service.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            from saas.notifications import create_platform_event_notification
            from warehouse.models import Tenant
            tenant = Tenant.objects.filter(id=getattr(user, 'tenant_id', None)).first()
            create_platform_event_notification(
                tenant=tenant,
                subscription=None,
                notif_type='SUPPORT_TICKET',
                severity='WARNING',
                title=f'Account deletion requested: {user.email or user.phone}',
                message=f'User {user.name} ({user.role}, {user.email or user.phone}) requested account deletion.\nReason: {reason or "Not provided"}',
                dedup_key=f'delreq:{user.id}:{__import__("django.utils.timezone", fromlist=["timezone"]).timezone.localdate().isoformat()}',
                initial_status='CALL_PENDING',
                send_email=True,
            )
        except Exception:
            pass

        try:
            from core.utils.audit import record_audit_log
            record_audit_log(
                action='ACCOUNT_DELETE_REQUEST',
                summary=f'Requested account deletion ({user.email or user.phone})',
                request=request,
                store=getattr(user, 'store', None),
                target_model='User',
                target_id=str(user.id),
            )
        except Exception:
            pass

        return Response({
            'submitted': True,
            'message': 'Your account deletion request has been submitted. Our team will verify and process deletion within 7 business days.',
        })


class GoogleAdminLoginView(APIView):
    """
    Industry-standard Google Sign-In for Owner/Admin/Authorized Staff accounts.
    - Requires GOOGLE_OAUTH_CLIENT_ID in backend .env.
    - Never auto-creates privileged accounts for unknown emails.
    """
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        expected_cid = (getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '') or '').strip()
        if not expected_cid:
            return Response(
                {'error': 'Google Sign-In is not configured on this server (set GOOGLE_OAUTH_CLIENT_ID in backend .env).'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        id_token = str(request.data.get('id_token') or request.data.get('credential') or '').strip()
        if not id_token:
            return Response({'error': 'Google credential token is required.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            ginfo = _verify_google_id_token(id_token, expected_cid)
        except Exception:
            return Response({'error': 'Invalid or expired Google sign-in token.'}, status=status.HTTP_401_UNAUTHORIZED)

        user = User.objects.filter(email__iexact=ginfo['email']).first()
        if not user:
            return Response(
                {'error': f'No ExiDash account found for {ginfo["email"]}. Ask your organization admin to add your account first.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not user.is_active:
            return Response({'error': 'Account is deactivated. Please contact your administrator.'}, status=status.HTTP_403_FORBIDDEN)

        if user.is_superuser and getattr(user, 'tenant_id', None) is None:
            return Response(
                {'error': 'Platform owner accounts cannot sign in through the customer login portal. Please use your private company console URL.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        tenant_slug = str(request.data.get('tenant_slug') or '').strip().lower()
        if tenant_slug:
            from warehouse.models import Tenant
            from core.utils.stores import is_global_admin, resolve_user_tenant_id
            branded_tenant = Tenant.objects.filter(slug__iexact=tenant_slug, is_active=True).first()
            if not branded_tenant:
                return Response({'error': 'Workspace not found or inactive.'}, status=status.HTTP_404_NOT_FOUND)
            if not is_global_admin(user) and resolve_user_tenant_id(user) != branded_tenant.id:
                return Response(
                    {'error': f'This account does not belong to {branded_tenant.name}. Please sign in through your own workspace link.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

        allowed_roles = [
            'ADMIN', 'MANAGER', 'CEO', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER',
            'ACCOUNTANT', 'CATALOG_MANAGER', 'EMPLOYEE', 'CASHIER',
        ]
        if user.role not in allowed_roles and not user.is_superuser and not user.is_staff:
            return Response({'error': 'Unauthorized: Staff & Admin access only.'}, status=status.HTTP_403_FORBIDDEN)

        refresh = RefreshToken.for_user(user)
        refresh['role'] = user.role
        refresh['designation'] = user.designation

        from .serializers import UserSerializer
        user_data = UserSerializer(user, context={'request': request}).data
        try:
            from core.utils.audit import record_audit_log
            record_audit_log(
                action='LOGIN',
                summary=f'Google Sign-In succeeded for {user.email}',
                request=request,
                store=getattr(user, 'store', None),
                target_model='User',
                target_id=str(user.id),
            )
        except Exception:
            pass

        return Response({
            'message': 'Google login successful',
            'token': str(refresh.access_token),
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'user': user_data,
            'matched_store_id': user.store_id,
        })


class BootstrapSuperAdminView(APIView):
    """
    One-time first-run setup endpoint to create the initial Company/Tenant + Super Admin account.
    Permanently locks itself (403) once ANY ADMIN or superuser exists in the database.
    Requires EXIDASH_SETUP_LICENSE_KEY in production (constant-time comparison).
    """
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'bootstrap'

    def post(self, request):
        import hashlib
        import hmac
        from django.db import transaction
        from django.db.models import Q
        from django.utils import timezone
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError as DjangoValidationError
        from warehouse.models import Tenant

        accepted_terms = request.data.get('accepted_terms')
        if accepted_terms is not True and str(accepted_terms).lower() not in ('true', '1', 'yes'):
            return Response(
                {'error': 'You must agree to the Terms & Conditions to complete setup.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        company_name = str(request.data.get('company_name') or '').strip()
        owner_name = str(request.data.get('name') or '').strip()
        email = str(request.data.get('email') or '').strip().lower()
        phone = normalize_phone_number(request.data.get('phone'))
        password = str(request.data.get('password') or '')
        confirm_password = str(request.data.get('confirm_password') or password)
        provided_license = str(request.data.get('license_key') or '').strip()

        if not company_name:
            return Response({'error': 'Business / Company Name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not owner_name:
            return Response({'error': 'Owner full name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not email:
            return Response({'error': 'Email address is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            validate_email(email)
        except DjangoValidationError:
            return Response({'error': 'Please enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(phone) != 10:
            return Response({'error': 'Please enter a valid 10-digit mobile number.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(password) < 8:
            return Response({'error': 'Password must be at least 8 characters long.'}, status=status.HTTP_400_BAD_REQUEST)
        if password != confirm_password:
            return Response({'error': 'Password and confirm password do not match.'}, status=status.HTTP_400_BAD_REQUEST)

        expected_key = (getattr(settings, 'EXIDASH_SETUP_LICENSE_KEY', '') or '').strip()
        if not expected_key and not settings.DEBUG:
            return Response(
                {'error': 'Setup activation key is not configured on this server. Set EXIDASH_SETUP_LICENSE_KEY.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if expected_key:
            if not provided_license or not hmac.compare_digest(provided_license, expected_key):
                return Response(
                    {'error': 'Invalid activation / license code. Please enter a valid code issued by ExiDash.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

        now = timezone.now()
        terms_ver = getattr(settings, 'EXIDASH_TERMS_VERSION', '2026.1')
        client_ip = _get_client_ip(request)

        with transaction.atomic():
            tenant, _ = Tenant.objects.select_for_update().get_or_create(
                slug='default',
                defaults={'name': company_name},
            )
            if User.objects.filter(Q(is_superuser=True) | Q(role='ADMIN')).exists():
                return Response(
                    {'error': 'ExiDash is already initialized. Please sign in with your administrator account.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            if User.objects.filter(email__iexact=email).exists():
                return Response({'error': 'An account with this email already exists.'}, status=status.HTTP_400_BAD_REQUEST)
            if User.objects.filter(phone=phone).exists():
                return Response({'error': 'An account with this mobile number already exists.'}, status=status.HTTP_400_BAD_REQUEST)

            tenant.name = company_name
            tenant.onboarding_completed = False
            if provided_license:
                tenant.license_key_hash = hashlib.sha256(provided_license.encode('utf-8')).hexdigest()
                tenant.license_verified_at = now
            tenant.save()

            admin_user = User.objects.create_superuser(
                phone=phone,
                email=email,
                password=password,
                name=owner_name,
                role='ADMIN',
                designation='Owner / Super Admin',
                terms_accepted_version=terms_ver,
                terms_accepted_at=now,
                terms_accepted_ip=client_ip,
            )

        refresh = RefreshToken.for_user(admin_user)
        refresh['role'] = admin_user.role
        refresh['designation'] = admin_user.designation

        from .serializers import UserSerializer
        return Response({
            'message': 'Super Admin account created successfully. Now create your first store.',
            'token': str(refresh.access_token),
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'user': UserSerializer(admin_user, context={'request': request}).data,
        }, status=status.HTTP_201_CREATED)


class AcceptTermsView(APIView):
    """Records acceptance of the latest Terms & Conditions for an authenticated staff user."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from django.utils import timezone
        accepted = request.data.get('accepted_terms')
        if accepted is not True and str(accepted).lower() not in ('true', '1', 'yes'):
            return Response(
                {'error': 'Please confirm that you agree to the Terms & Conditions.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        terms_ver = getattr(settings, 'EXIDASH_TERMS_VERSION', '2026.1')
        request.user.terms_accepted_version = terms_ver
        request.user.terms_accepted_at = timezone.now()
        request.user.terms_accepted_ip = _get_client_ip(request)
        request.user.save(update_fields=['terms_accepted_version', 'terms_accepted_at', 'terms_accepted_ip'])

        from .serializers import UserSerializer
        return Response({
            'message': 'Terms & Conditions accepted.',
            'terms_version': terms_ver,
            'user': UserSerializer(request.user, context={'request': request}).data,
        })

from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated
from .models import Address
from .serializers import AddressSerializer

def _find_nearest_store(lat, lng):
    """
    Helper: Returns the servicing active Store within delivery geofence/radius
    for the given coordinates, or None if no store covers the area.
    """
    from core.utils.geofence import find_store_and_zone_for_point
    store, _, _ = find_store_and_zone_for_point(lat, lng)
    return store




class AddressViewSet(viewsets.ModelViewSet):
    serializer_class = AddressSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        # SECURITY CHECK: Only allow users to see their own addresses
        return Address.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        # If this is set to default, unset other defaults
        if serializer.validated_data.get('is_default', False):
            Address.objects.filter(user=self.request.user).update(is_default=False)
            
        lat = serializer.validated_data.get('latitude')
        lng = serializer.validated_data.get('longitude')
        nearest_wh = _find_nearest_store(lat, lng) if (lat and lng) else None
            
        address = serializer.save(user=self.request.user, nearest_store=nearest_wh)

        # Sync user name
        if not self.request.user.name and address.name:
            self.request.user.name = address.name
            self.request.user.save()
        
    def perform_update(self, serializer):
        if serializer.validated_data.get('is_default', False):
            Address.objects.filter(user=self.request.user).update(is_default=False)
            
        # Get lat/lng from validated_data or fallback to existing instance values
        lat = serializer.validated_data.get('latitude', serializer.instance.latitude)
        lng = serializer.validated_data.get('longitude', serializer.instance.longitude)
        nearest_wh = _find_nearest_store(lat, lng) if (lat and lng) else None

        address = serializer.save(nearest_store=nearest_wh)

from rest_framework.decorators import action
from .models import WishlistItem
from .serializers import WishlistItemSerializer
from catalog.models import Product

class WishlistViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated]

    def list(self, request):
        wishlist = WishlistItem.objects.filter(
            user=request.user, product__sku_status='LIVE', product__is_active=True
        ).select_related(
            'product__category', 'product__brand'
        ).prefetch_related(
            'product__store_products'
        )
        serializer = WishlistItemSerializer(wishlist, many=True, context={'request': request})
        return Response(serializer.data)

    @action(detail=False, methods=['post'])
    def toggle(self, request):
        product_id = request.data.get('product_id')
        try:
            pid = int(product_id)
        except (ValueError, TypeError):
            return Response({'error': 'Valid product_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            product = Product.objects.get(id=pid)
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=status.HTTP_404_NOT_FOUND)

        if product.sku_status != 'LIVE' or not product.is_active:
            return Response({'error': 'Product is not available'}, status=status.HTTP_400_BAD_REQUEST)

        wishlist_item, created = WishlistItem.objects.get_or_create(user=request.user, product=product)
        if not created:
            wishlist_item.delete()
            return Response({'status': 'removed', 'product_id': pid})
        else:
            return Response({'status': 'added', 'product_id': pid})

    @action(detail=False, methods=['post'])
    def sync(self, request):
        product_ids = request.data.get('product_ids', [])
        if not isinstance(product_ids, list):
            product_ids = []
        for raw_pid in product_ids:
            try:
                pid = int(raw_pid)
                product = Product.objects.get(id=pid)
                if product.sku_status != 'LIVE' or not product.is_active:
                    continue
                WishlistItem.objects.get_or_create(user=request.user, product=product)
            except (Product.DoesNotExist, ValueError, TypeError):
                continue
        
        wishlist = WishlistItem.objects.filter(
            user=request.user, product__sku_status='LIVE', product__is_active=True
        ).select_related(
            'product__category', 'product__brand'
        ).prefetch_related(
            'product__store_products'
        )
        serializer = WishlistItemSerializer(wishlist, many=True, context={'request': request})
        return Response(serializer.data)

class SwitchStoreView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from core.utils.stores import parse_store_id
        from warehouse.models import Store

        raw_store_id = request.data.get('store_id')
        if raw_store_id in [None, '', 'null', 'all', 'global']:
            return Response(
                {'error': 'Cross-store / Global mode is disabled. Please select a specific store.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        store_id = parse_store_id(raw_store_id)
        if not store_id:
            return Response({'error': 'Invalid store_id'}, status=status.HTTP_400_BAD_REQUEST)

        # Strict tenant- and store-scoped access check
        from core.utils.stores import user_can_access_store
        if not user_can_access_store(request.user, store_id):
            return Response({'error': 'Unauthorized to access this store'}, status=status.HTTP_403_FORBIDDEN)

        store = Store.objects.filter(id=store_id, is_active=True, tenant__is_active=True).first()
        if not store:
            return Response({'error': 'Active store not found'}, status=status.HTTP_404_NOT_FOUND)

        # Enforce plan channel/hub entitlements & role compatibility on store switch
        from core.utils.stores import is_global_admin
        if not is_global_admin(request.user):
            from saas.entitlements import get_tenant_subscription
            sub = get_tenant_subscription(store.tenant_id, auto_create=True)
            if sub:
                p = sub.plan
                st = store.store_type
                if st in ('SUPER_STORE', 'RETAIL_STORE') and (not p.allow_pos or p.max_super_stores == 0):
                    return Response(
                        {
                            'error': f'Walk-in POS Stores are not included in your "{p.name}" plan.',
                            'code': 'STORE_TYPE_NOT_IN_PLAN',
                        },
                        status=status.HTTP_403_FORBIDDEN,
                    )
                if st == 'DARK_STORE' and (not p.allow_online or p.max_dark_stores == 0):
                    return Response(
                        {
                            'error': f'Online Dark Stores are not included in your "{p.name}" plan.',
                            'code': 'STORE_TYPE_NOT_IN_PLAN',
                        },
                        status=status.HTTP_403_FORBIDDEN,
                    )
                if st == 'MEGA_STORE' and (not p.allow_mega_hub or p.max_mega_stores == 0):
                    return Response(
                        {
                            'error': f'Mega Hub HQ facilities are not included in your "{p.name}" single-store plan.',
                            'code': 'STORE_TYPE_NOT_IN_PLAN',
                        },
                        status=status.HTTP_403_FORBIDDEN,
                    )

            role = (getattr(request.user, 'role', '') or '').upper()
            st = store.store_type
            if role == 'CASHIER' and st not in ('SUPER_STORE', 'RETAIL_STORE'):
                return Response(
                    {'error': 'POS Cashiers can only open Walk-in Super Stores.', 'code': 'ROLE_INCOMPATIBLE_WITH_STORE'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            if role == 'PICKER_PACKER' and st in ('SUPER_STORE', 'RETAIL_STORE'):
                return Response(
                    {'error': 'Picker & Packer staff can only open Dark Stores or Mega Hubs.', 'code': 'ROLE_INCOMPATIBLE_WITH_STORE'},
                    status=status.HTTP_403_FORBIDDEN,
                )

        request.user.store = store
        request.user.save(update_fields=['store'])
        from .serializers import UserSerializer
        return Response({
            'message': f'Switched to store: {store.name}',
            'store_id': store.id,
            'user': UserSerializer(request.user, context={'request': request}).data,
        })


class CurrentUserView(APIView):
    """Returns the live authenticated user profile, assigned stores, and hub mode status."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .serializers import UserSerializer
        return Response(UserSerializer(request.user, context={'request': request}).data)


class CustomerWalletView(APIView):
    """Returns authenticated customer's wallet summary and recent passbook transactions."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .serializers import CustomerWalletSerializer, WalletTransactionSerializer
        from .wallet_service import get_or_create_wallet

        wallet = get_or_create_wallet(request.user)
        try:
            limit = min(100, max(10, int(request.query_params.get('limit', 50))))
        except (TypeError, ValueError):
            limit = 50
        txs = wallet.transactions.select_related('order', 'created_by')[:limit]
        data = CustomerWalletSerializer(wallet).data
        data['transactions'] = WalletTransactionSerializer(txs, many=True).data
        return Response(data)


class WalletTopupInitiateView(APIView):
    """Creates a Razorpay topup intent for adding funds into the customer's wallet."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from decimal import Decimal
        import uuid
        from .models import WalletTopupOrder
        from .wallet_service import get_or_create_wallet, _parse_positive_amount, WalletError

        try:
            amt = _parse_positive_amount(request.data.get('amount'))
        except WalletError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if amt < Decimal('10.00'):
            return Response({'error': 'Minimum add money amount is ₹10.'}, status=status.HTTP_400_BAD_REQUEST)
        if amt > Decimal('25000.00'):
            return Response({'error': 'Maximum single add money limit is ₹25,000.'}, status=status.HTTP_400_BAD_REQUEST)

        wallet = get_or_create_wallet(request.user)
        if wallet.is_frozen:
            return Response({'error': 'Your wallet is currently frozen. Please contact support.'}, status=status.HTTP_403_FORBIDDEN)

        amount_paise = int((amt * 100).quantize(Decimal('1')))
        receipt = f"WLT_{request.user.id}_{uuid.uuid4().hex[:8].upper()}"

        rzp_key = getattr(settings, 'RAZORPAY_KEY_ID', '').strip()
        if not rzp_key:
            return Response(
                {'error': 'Online payment gateway is not configured on the server (set RAZORPAY_KEY_ID in backend .env).'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        razorpay_order_id = f"order_{receipt}"
        try:
            import razorpay as rzp_sdk
        except ImportError:
            rzp_sdk = None

        rzp_secret = getattr(settings, 'RAZORPAY_KEY_SECRET', '')
        if rzp_sdk and rzp_key and rzp_secret not in ('placeholder_secret', ''):
            try:
                client = rzp_sdk.Client(auth=(settings.RAZORPAY_KEY_ID, rzp_secret))
                rzp_ord = client.order.create({
                    'amount': amount_paise,
                    'currency': 'INR',
                    'receipt': receipt,
                    'payment_capture': '1',
                })
                razorpay_order_id = rzp_ord['id']
            except Exception as exc:
                if not (settings.DEBUG or getattr(settings, 'TEST_MODE', False)):
                    return Response({'error': f'Payment gateway unavailable: {exc}'}, status=status.HTTP_502_BAD_GATEWAY)

        topup = WalletTopupOrder.objects.create(
            wallet=wallet,
            amount=amt,
            razorpay_order_id=razorpay_order_id,
            status='PENDING',
        )

        return Response({
            'topup_id': topup.id,
            'amount': float(amt),
            'amount_paise': amount_paise,
            'razorpay_key': rzp_key,
            'razorpay_order_id': razorpay_order_id,
        }, status=status.HTTP_201_CREATED)


class WalletTopupVerifyView(APIView):
    """Verifies Razorpay topup payment and atomically credits customer's wallet idempotently."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from django.db import transaction
        from django.utils import timezone
        from .models import WalletTopupOrder
        from .wallet_service import credit_wallet, WalletError
        from .serializers import CustomerWalletSerializer, WalletTransactionSerializer

        razorpay_order_id = str(request.data.get('razorpay_order_id') or '').strip()
        razorpay_payment_id = str(request.data.get('razorpay_payment_id') or '').strip()
        razorpay_signature = str(request.data.get('razorpay_signature') or '').strip()

        if not razorpay_order_id or not razorpay_payment_id:
            return Response(
                {'error': 'razorpay_order_id and razorpay_payment_id are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            import razorpay as rzp_sdk
        except ImportError:
            rzp_sdk = None

        rzp_secret = getattr(settings, 'RAZORPAY_KEY_SECRET', '')
        rzp_key = getattr(settings, 'RAZORPAY_KEY_ID', '')
        is_test_bypass = (settings.DEBUG or getattr(settings, 'TEST_MODE', False)) and (
            rzp_secret in ('placeholder_secret', '') or rzp_key.startswith('rzp_test_')
        )

        if not is_test_bypass:
            if not rzp_sdk:
                return Response({'error': 'Razorpay SDK unavailable.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
            try:
                client = rzp_sdk.Client(auth=(rzp_key, rzp_secret))
                client.utility.verify_payment_signature({
                    'razorpay_order_id': razorpay_order_id,
                    'razorpay_payment_id': razorpay_payment_id,
                    'razorpay_signature': razorpay_signature,
                })
            except Exception as exc:
                return Response({'error': f'Payment signature verification failed: {exc}'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            topup = WalletTopupOrder.objects.select_for_update().filter(
                razorpay_order_id=razorpay_order_id,
                wallet__user=request.user,
            ).first()
            if not topup:
                return Response({'error': 'Top-up order not found.'}, status=status.HTTP_404_NOT_FOUND)

            if topup.status == 'PAID':
                wallet_data = CustomerWalletSerializer(topup.wallet).data
                return Response({'message': 'Wallet already credited.', 'wallet': wallet_data})

            if WalletTopupOrder.objects.filter(razorpay_payment_id=razorpay_payment_id).exclude(pk=topup.pk).exists():
                return Response(
                    {'error': 'This payment ID has already been applied to another top-up.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                wallet, tx = credit_wallet(
                    request.user,
                    topup.amount,
                    category='TOPUP_RAZORPAY',
                    reference_id=razorpay_payment_id,
                    description=f'Added money via Razorpay ({razorpay_payment_id})',
                )
            except WalletError as exc:
                return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

            topup.razorpay_payment_id = razorpay_payment_id
            topup.status = 'PAID'
            topup.paid_at = timezone.now()
            topup.save(update_fields=['razorpay_payment_id', 'status', 'paid_at'])

        return Response({
            'message': f'₹{topup.amount:.2f} added to your wallet!',
            'wallet': CustomerWalletSerializer(wallet).data,
            'transaction': WalletTransactionSerializer(tx).data,
        })


class SelfProfileUpdateView(APIView):
    """Self-service profile update (name & email only — never allows changing role/tenant/store)."""
    permission_classes = [IsAuthenticated]

    def patch(self, request):
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError as DjangoValidationError
        from .serializers import UserSerializer

        user = request.user
        name = request.data.get('name')
        email = request.data.get('email')
        updated_fields = []

        if name is not None:
            clean_name = str(name).strip()
            if len(clean_name) < 2:
                return Response({'error': 'Full name must be at least 2 characters.'}, status=status.HTTP_400_BAD_REQUEST)
            user.name = clean_name[:150]
            updated_fields.append('name')

        if email is not None:
            clean_email = str(email).strip().lower()
            if clean_email:
                try:
                    validate_email(clean_email)
                except DjangoValidationError:
                    return Response({'error': 'Please enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)
                if User.objects.filter(email__iexact=clean_email).exclude(pk=user.pk).exists():
                    return Response({'error': 'This email address is already linked to another account.'}, status=status.HTTP_400_BAD_REQUEST)
                user.email = clean_email
                updated_fields.append('email')

        if updated_fields:
            user.save(update_fields=updated_fields)
            try:
                from core.utils.audit import record_audit_log
                record_audit_log(
                    action='SETTINGS_UPDATE',
                    summary=f'Updated own account profile fields: {", ".join(updated_fields)}',
                    request=request,
                    store=getattr(user, 'store', None),
                    target_model='User',
                    target_id=str(user.id),
                )
            except Exception:
                pass

        return Response({
            'message': 'Profile updated successfully.',
            'user': UserSerializer(user, context={'request': request}).data,
        })


class ChangePasswordView(APIView):
    """Self-service password change requiring current password verification."""
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        from .serializers import UserSerializer

        user = request.user
        current_password = str(request.data.get('current_password') or '')
        new_password = str(request.data.get('new_password') or '')
        confirm_password = str(request.data.get('confirm_password') or new_password)

        if not current_password or not new_password:
            return Response({'error': 'Current password and new password are required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not user.check_password(current_password):
            return Response({'error': 'Current password is incorrect.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(new_password) < 8:
            return Response({'error': 'New password must be at least 8 characters long.'}, status=status.HTTP_400_BAD_REQUEST)
        if new_password != confirm_password:
            return Response({'error': 'New password and confirmation do not match.'}, status=status.HTTP_400_BAD_REQUEST)
        if new_password == current_password:
            return Response({'error': 'New password must be different from your current password.'}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        user.save(update_fields=['password'])

        # Blacklist previous refresh tokens for security hygiene
        try:
            from rest_framework_simplejwt.token_blacklist.models import OutstandingToken, BlacklistedToken
            for ot in OutstandingToken.objects.filter(user=user):
                BlacklistedToken.objects.get_or_create(token=ot)
        except Exception:
            pass

        refresh = RefreshToken.for_user(user)
        refresh['role'] = user.role
        refresh['designation'] = user.designation

        try:
            from core.utils.audit import record_audit_log
            record_audit_log(
                action='PASSWORD_CHANGE',
                summary=f'Changed own account password ({user.email or user.phone})',
                request=request,
                store=getattr(user, 'store', None),
                target_model='User',
                target_id=str(user.id),
            )
        except Exception:
            pass

        return Response({
            'message': 'Password updated and other sessions revoked.',
            'token': str(refresh.access_token),
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'user': UserSerializer(user, context={'request': request}).data,
        })


class LogoutAllSessionsView(APIView):
    """Revoke all outstanding refresh tokens and active access tokens for the signed-in user."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from users.authentication import revoke_user_sessions
        revoked = revoke_user_sessions(request.user, revoke_store_devices=True, reason='logout_all')
        return Response({'message': 'Signed out from all devices.', 'revoked_tokens': revoked})


def _forgot_pwd_cache_key(email):
    import hashlib
    return 'forgot_pwd_otp:' + hashlib.sha256(email.strip().lower().encode('utf-8')).hexdigest()


class ForgotPasswordRequestView(APIView):
    """Public self-serve password reset OTP request (strictly excludes standalone Platform Owners)."""
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        import secrets
        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError as DjangoValidationError
        from django.core.mail import send_mail

        email = str(request.data.get('email') or '').strip().lower()
        try:
            validate_email(email)
        except DjangoValidationError:
            return Response({'error': 'Please enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)

        user = User.objects.filter(email__iexact=email, is_active=True).first()
        # Never allow resetting standalone Platform Owner accounts via the public customer reset flow
        is_platform_owner = bool(user and user.is_superuser and getattr(user, 'tenant_id', None) is None)
        email_backend = (getattr(settings, 'EMAIL_BACKEND', '') or '').lower()
        smtp_ready = 'smtp' in email_backend and bool((getattr(settings, 'EMAIL_HOST_USER', '') or '').strip())

        if not smtp_ready and not settings.DEBUG:
            return Response(
                {'error': 'Password reset email is not configured on this server. Please contact support.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        if not user or is_platform_owner:
            return Response({
                'sent': True,
                'delivery_mode': 'smtp' if smtp_ready else 'debug',
                'message': 'If an eligible account exists for this email, a 6-digit reset code has been sent.',
            })

        otp = f'{secrets.randbelow(900000) + 100000}'
        cache.set(_forgot_pwd_cache_key(email), {'otp': otp, 'attempts': 0, 'user_id': user.id}, timeout=600)

        sent = False
        if smtp_ready:
            from_email = (getattr(settings, 'DEFAULT_FROM_EMAIL', '') or getattr(settings, 'EMAIL_HOST_USER', '') or 'noreply@exidash.com').strip()
            try:
                send_mail(
                    'ExiDash — Password reset verification code',
                    f'Your ExiDash password reset code is: {otp}\n\nThis code expires in 10 minutes. If you did not request this, ignore this email.',
                    from_email,
                    [email],
                    fail_silently=False,
                )
                sent = True
            except Exception:
                sent = False

        if not sent and not settings.DEBUG:
            return Response({'error': 'Could not send reset email right now. Please try again later.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        resp = {
            'sent': True,
            'delivery_mode': 'smtp' if sent else 'debug',
            'expires_in_seconds': 600,
            'message': 'If an eligible account exists for this email, a 6-digit reset code has been sent.' if sent else 'Local dev mode (SMTP not configured): use the code below to reset your password.',
        }
        if not sent and settings.DEBUG:
            resp['debug_otp'] = otp
        return Response(resp)


class ForgotPasswordConfirmView(APIView):
    """Verify 6-digit reset OTP, set new password, and revoke existing refresh tokens."""
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        import hmac

        email = str(request.data.get('email') or '').strip().lower()
        otp = str(request.data.get('otp') or '').strip()
        new_password = str(request.data.get('new_password') or '')
        confirm_password = str(request.data.get('confirm_password') or new_password)

        if not email or len(otp) != 6 or not otp.isdigit():
            return Response({'error': 'Enter your email and the 6-digit reset code.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(new_password) < 8:
            return Response({'error': 'New password must be at least 8 characters long.'}, status=status.HTTP_400_BAD_REQUEST)
        if new_password != confirm_password:
            return Response({'error': 'Passwords do not match.'}, status=status.HTTP_400_BAD_REQUEST)

        key = _forgot_pwd_cache_key(email)
        rec = cache.get(key)
        if not rec:
            return Response({'error': 'Reset code expired or invalid. Please request a new code.'}, status=status.HTTP_400_BAD_REQUEST)

        attempts = int(rec.get('attempts', 0))
        if attempts >= 5:
            cache.delete(key)
            return Response({'error': 'Too many incorrect attempts. Please request a new reset code.'}, status=status.HTTP_429_TOO_MANY_REQUESTS)

        if not hmac.compare_digest(str(rec.get('otp') or ''), otp):
            rec['attempts'] = attempts + 1
            cache.set(key, rec, timeout=600)
            return Response({'error': 'Incorrect reset code.'}, status=status.HTTP_400_BAD_REQUEST)

        user = User.objects.filter(id=rec.get('user_id'), email__iexact=email, is_active=True).first()
        if not user or (user.is_superuser and getattr(user, 'tenant_id', None) is None):
            cache.delete(key)
            return Response({'error': 'Account not eligible for public password reset.'}, status=status.HTTP_403_FORBIDDEN)

        cache.delete(key)
        user.set_password(new_password)
        user.save(update_fields=['password'])

        try:
            from rest_framework_simplejwt.token_blacklist.models import OutstandingToken, BlacklistedToken
            for ot in OutstandingToken.objects.filter(user=user):
                BlacklistedToken.objects.get_or_create(token=ot)
        except Exception:
            pass

        try:
            from core.utils.audit import record_audit_log
            record_audit_log(
                action='PASSWORD_CHANGE',
                summary=f'Password reset completed via email OTP for {user.email}',
                request=request,
                store=getattr(user, 'store', None),
                target_model='User',
                target_id=str(user.id),
            )
        except Exception:
            pass

        return Response({'message': 'Password updated successfully. You can now sign in with your new password.'})


