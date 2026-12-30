import random
import re
from django.db import transaction
from django.db.models import Q
from django.conf import settings
from django.core.cache import cache
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken
from core.utils.notifications import send_sms_otp

User = get_user_model()

from ..models import Vendor, PartnerApplication
from warehouse.models import Store

STAFF_ROLES_PROTECTED = ('ADMIN', 'CEO', 'MANAGER', 'EMPLOYEE', 'CASHIER', 'RIDER')


def _clean_phone_10(phone_str):
    cleaned = re.sub(r'\D', '', str(phone_str or '').strip())
    if cleaned.startswith('91') and len(cleaned) == 12:
        cleaned = cleaned[2:]
    elif cleaned.startswith('0') and len(cleaned) == 11:
        cleaned = cleaned[1:]
    return cleaned[-10:] if len(cleaned) >= 10 else cleaned


def _phone_variants_q(phone_str, field='phone'):
    """Match normalized Indian phone formats (+91, 91, 0, plain 10-digit) without unsafe substring collisions."""
    clean = _clean_phone_10(phone_str)
    if not clean:
        return Q(pk__in=[])
    if len(clean) == 10:
        variants = {clean, f'+91{clean}', f'91{clean}', f'0{clean}'}
        return Q(**{f'{field}__in': list(variants)})
    return Q(**{field: clean})


def _is_protected_non_partner_user(user):
    return bool(
        user
        and (
            getattr(user, 'is_staff', False)
            or getattr(user, 'is_superuser', False)
            or getattr(user, 'role', '') in STAFF_ROLES_PROTECTED
        )
    )


def _extract_param(request, *keys):
    for key in keys:
        val = None
        if hasattr(request, 'data') and isinstance(request.data, dict):
            val = request.data.get(key)
        if val in (None, '') and hasattr(request, 'query_params'):
            val = request.query_params.get(key)
        if val not in (None, ''):
            return str(val).strip()
    return ''


def resolve_partner_store(request, *, require_enabled=True, require_store=True):
    """
    Resolve target Store for a Partner Portal request.
    Accepts store_code/store (short_code or numeric ID) and optional tenant/tenant_slug.
    Returns (store, error_response).
    """
    store_code = _extract_param(request, 'store_code', 'store')
    tenant_slug = _extract_param(request, 'tenant', 'tenant_slug')

    if not store_code:
        if require_store:
            return None, Response(
                {
                    'error': 'Store code is required to access the Partner Portal.',
                    'code': 'STORE_CODE_REQUIRED',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return None, None

    qs = Store.objects.filter(is_active=True).select_related('tenant')
    if tenant_slug:
        qs = qs.filter(tenant__slug__iexact=tenant_slug, tenant__is_active=True)

    if store_code.isdigit():
        matches = list(qs.filter(id=int(store_code))[:2])
    else:
        matches = list(qs.filter(short_code__iexact=store_code)[:2])

    if not matches:
        return None, Response(
            {
                'error': 'Store not found or inactive. Please verify the Partner Portal link.',
                'code': 'STORE_NOT_FOUND',
            },
            status=status.HTTP_404_NOT_FOUND,
        )

    if len(matches) > 1:
        return None, Response(
            {
                'error': 'Multiple businesses share this store code. Please use the full tenant link (/partners/<tenant>/<store_code>).',
                'code': 'STORE_AMBIGUOUS',
            },
            status=status.HTTP_409_CONFLICT,
        )

    store = matches[0]
    if require_enabled and not getattr(store, 'partner_portal_enabled', False):
        return store, Response(
            {
                'error': f'Partner Portal is currently disabled for {store.pos_display_name or store.name}.',
                'code': 'PARTNER_PORTAL_DISABLED',
                'store_name': store.name,
                'display_name': store.pos_display_name or store.name,
                'store_code': store.short_code or str(store.id),
                'tenant_slug': store.tenant.slug if store.tenant_id else '',
            },
            status=status.HTTP_403_FORBIDDEN,
        )

    return store, None


class PartnerPortalConfigView(APIView):
    """
    Public API returning safe branding, portal status, categories, and commission slabs
    for a specific store's Partner Portal.
    GET /api/vendors/partner-portal/config/?store_code=BRS&tenant=default
    """
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        store, err = resolve_partner_store(request, require_enabled=False, require_store=True)
        if err:
            return err

        from catalog.models import Category
        from ..models import CategoryCommissionSlab

        display_name = (store.pos_display_name or store.name or '').strip()
        logo_url = ''
        if getattr(store, 'logo', None):
            try:
                logo_url = request.build_absolute_uri(store.logo.url)
            except Exception:
                try:
                    logo_url = store.logo.url
                except Exception:
                    logo_url = ''

        enabled = bool(getattr(store, 'partner_portal_enabled', False))
        base_payload = {
            'found': True,
            'enabled': enabled,
            'store_id': store.id,
            'store_name': store.name,
            'display_name': display_name,
            'store_code': store.short_code or str(store.id),
            'store_type': store.store_type,
            'tenant_slug': store.tenant.slug if store.tenant_id else '',
            'tenant_name': store.tenant.name if store.tenant_id else display_name,
            'logo_url': logo_url,
            'address': store.address or '',
            'support_phone': store.support_phone or '',
            'support_email': store.support_email or '',
            'website_url': store.website_url or '',
        }

        if not enabled:
            base_payload['message'] = f'Partner Portal is currently disabled for {display_name}.'
            base_payload['categories'] = []
            base_payload['commission_slabs'] = []
            return Response(base_payload)

        cats = list(
            Category.objects.filter(tenant_id=store.tenant_id)
            .order_by('name')
            .values('id', 'name')
        )
        slabs = [
            {
                'id': s.id,
                'category': s.category_id,
                'category_name': s.category.name,
                'default_commission_percentage': float(s.default_commission_percentage),
                'min_commission_amount': float(s.min_commission_amount or 0),
                'notes': s.notes or '',
                'is_active': s.is_active,
            }
            for s in CategoryCommissionSlab.objects.filter(
                category__tenant_id=store.tenant_id,
                is_active=True,
            ).select_related('category').order_by('category__name')
        ]
        base_payload['categories'] = cats
        base_payload['commission_slabs'] = slabs
        return Response(base_payload)


def _check_user_tenant_conflict(user, store):
    if user and store and getattr(user, 'tenant_id', None) and user.tenant_id != store.tenant_id:
        return Response(
            {'error': 'This mobile number is already registered with another business workspace.'},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


class PartnerAuthSendOTPView(APIView):
    """
    Public API:
    Generates and sends SMS OTP to verify mobile number for Partner registration or OTP login.
    POST /api/vendors/partner-portal/send-otp/
    Body: {"phone": "8787670623", "store_code": "BRS", "tenant": "default"}
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        store, err = resolve_partner_store(request, require_enabled=True, require_store=True)
        if err:
            return err

        phone = _clean_phone_10(request.data.get('phone'))
        if not phone or len(phone) != 10:
            return Response({'error': 'Valid 10-digit mobile number is required.'}, status=status.HTTP_400_BAD_REQUEST)

        if not getattr(settings, 'DEBUG', False):
            rate_limit_key = f"partner_otp_rate_{store.tenant_id}_{phone}"
            rate_count = cache.get(rate_limit_key, 0)
            if rate_count >= 5:
                return Response(
                    {'error': 'Too many OTP requests. Please wait 5 minutes before trying again.'},
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )
            cache.set(rate_limit_key, rate_count + 1, timeout=300)

        existing_user = User.objects.filter(_phone_variants_q(phone)).first()
        if existing_user:
            if not existing_user.is_active:
                return Response({'error': 'Account is deactivated. Contact support.'}, status=status.HTTP_403_FORBIDDEN)
            if _is_protected_non_partner_user(existing_user):
                return Response({'error': 'Staff/Rider numbers cannot be used on Partner Portal.'}, status=status.HTTP_403_FORBIDDEN)
            conflict = _check_user_tenant_conflict(existing_user, store)
            if conflict:
                return conflict

        otp = '1234' if getattr(settings, 'DEBUG', False) else str(random.randint(1000, 9999))
        cache.set(f"partner_otp_{store.tenant_id}_{phone}", otp, timeout=600)
        cache.delete(f"partner_otp_attempts_{store.tenant_id}_{phone}")
        send_sms_otp(phone, otp)

        user_exists = bool(existing_user and (not existing_user.tenant_id or existing_user.tenant_id == store.tenant_id))
        vendor_exists = Vendor.objects.filter(
            _phone_variants_q(phone),
            tenant_id=store.tenant_id,
            vendor_type='CONSIGNMENT_PARTNER',
        ).exists()
        app = PartnerApplication.objects.filter(_phone_variants_q(phone), tenant_id=store.tenant_id).first()

        resp_payload = {
            'success': True,
            'message': 'Verification OTP sent successfully to your mobile number.',
            'phone': phone,
            'is_registered': user_exists or vendor_exists or bool(app),
        }
        if getattr(settings, 'DEBUG', False):
            resp_payload['demo_otp'] = otp
        return Response(resp_payload)


class PartnerAuthVerifyOTPView(APIView):
    """
    Public API:
    Verifies 4-digit OTP. Marks phone as verified in Redis cache for registration/password set.
    POST /api/vendors/partner-portal/verify-otp/
    Body: {"phone": "8787670623", "otp": "1234", "store_code": "BRS", "tenant": "default"}
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        store, err = resolve_partner_store(request, require_enabled=True, require_store=True)
        if err:
            return err

        phone = _clean_phone_10(request.data.get('phone'))
        otp = str(request.data.get('otp') or '').strip()

        if not phone or len(phone) != 10:
            return Response({'error': 'Valid 10-digit mobile number is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not otp:
            return Response({'error': 'OTP is required.'}, status=status.HTTP_400_BAD_REQUEST)

        attempts_key = f"partner_otp_attempts_{store.tenant_id}_{phone}"
        attempts = cache.get(attempts_key, 0)
        if attempts >= 5:
            cache.delete(f"partner_otp_{store.tenant_id}_{phone}")
            return Response({'error': 'Too many invalid OTP attempts. Please request a new OTP.'}, status=status.HTTP_429_TOO_MANY_REQUESTS)

        cached_otp = cache.get(f"partner_otp_{store.tenant_id}_{phone}")
        _test_bypass = getattr(settings, 'DEBUG', False)
        is_valid = (cached_otp and cached_otp == otp) or (_test_bypass and otp == '1234')

        if not is_valid:
            cache.set(attempts_key, attempts + 1, timeout=600)
            return Response({'error': 'Invalid or expired OTP. Please try again or request a new OTP.'}, status=status.HTTP_400_BAD_REQUEST)
        cache.delete(attempts_key)

        cache.set(f"partner_phone_verified_{store.tenant_id}_{phone}", True, timeout=1800)

        user = User.objects.filter(_phone_variants_q(phone)).first()
        if user and not user.is_active:
            return Response({'error': 'Account is deactivated. Contact Admin.'}, status=status.HTTP_403_FORBIDDEN)
        if _is_protected_non_partner_user(user):
            return Response({'error': 'Staff/Rider accounts cannot authenticate via Partner Portal.'}, status=status.HTTP_403_FORBIDDEN)
        conflict = _check_user_tenant_conflict(user, store)
        if conflict:
            return conflict
        vendor = Vendor.objects.filter(
            _phone_variants_q(phone),
            tenant_id=store.tenant_id,
            vendor_type='CONSIGNMENT_PARTNER',
        ).first()
        app = PartnerApplication.objects.filter(_phone_variants_q(phone), tenant_id=store.tenant_id).first()

        has_password = bool(user and user.has_usable_password())

        return Response({
            'success': True,
            'verified': True,
            'phone_verified': True,
            'phone': phone,
            'message': 'Mobile number verified successfully.',
            'has_account': bool(user or vendor or app),
            'has_password': has_password,
            'is_partner': bool(vendor),
            'has_application': bool(app)
        })


class PartnerAuthLoginView(APIView):
    """
    Mandatory Partner Authentication API:
    Authenticates registered Consignment Partners using Mobile Number + Password,
    strictly scoped to the requested store's tenant.
    POST /api/vendors/partner-portal/login/
    Body: {"phone": "8787670623", "password": "...", "store_code": "BRS", "tenant": "default"}
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        store, err = resolve_partner_store(request, require_enabled=True, require_store=True)
        if err:
            return err

        phone = _clean_phone_10(request.data.get('phone'))
        password = str(request.data.get('password') or '').strip()

        if not phone or len(phone) != 10:
            return Response({'error': 'Please enter a valid 10-digit registered mobile number.'}, status=status.HTTP_400_BAD_REQUEST)
        if not password:
            return Response({'error': 'Password is required to log in.'}, status=status.HTTP_400_BAD_REQUEST)

        user = User.objects.filter(_phone_variants_q(phone)).first()
        vendor = Vendor.objects.filter(
            _phone_variants_q(phone),
            tenant_id=store.tenant_id,
            vendor_type='CONSIGNMENT_PARTNER',
        ).first()
        app = PartnerApplication.objects.filter(_phone_variants_q(phone), tenant_id=store.tenant_id).first()

        if user and not user.is_active:
            return Response({'error': 'Account is deactivated. Contact Admin.'}, status=status.HTTP_403_FORBIDDEN)
        if _is_protected_non_partner_user(user):
            return Response({'error': 'Staff/Rider accounts cannot log in on Partner Portal.'}, status=status.HTTP_403_FORBIDDEN)
        conflict = _check_user_tenant_conflict(user, store)
        if conflict:
            return conflict

        if not user and vendor:
            return Response({
                'error': 'Please use "Login with OTP" on first sign-in to set your Partner password.'
            }, status=status.HTTP_401_UNAUTHORIZED)

        if not user:
            if app:
                return Response({
                    'error': f'Application ({app.application_number}) is currently under review. Please wait for store procurement approval or use Login with OTP.'
                }, status=status.HTTP_403_FORBIDDEN)
            return Response({'error': 'No registered partner account found with this phone number for this store. Please register your brand.'}, status=status.HTTP_404_NOT_FOUND)

        if not vendor and not app:
            return Response({'error': 'No partner account found for this store. Please apply as a partner first.'}, status=status.HTTP_404_NOT_FOUND)

        if not user.check_password(password):
            return Response({'error': 'Incorrect password. Please verify your credentials or login using OTP.'}, status=status.HTTP_401_UNAUTHORIZED)

        if vendor and not vendor.user:
            vendor.user = user
            vendor.save(update_fields=['user'])

        update_fields = []
        if user.role != 'PARTNER' and not _is_protected_non_partner_user(user):
            user.role = 'PARTNER'
            update_fields.append('role')
        if not user.tenant_id:
            user.tenant = store.tenant
            update_fields.append('tenant')
        if update_fields:
            user.save(update_fields=update_fields)

        refresh = RefreshToken.for_user(user)
        refresh['role'] = 'PARTNER'
        refresh['tenant_id'] = store.tenant_id

        display_name = store.pos_display_name or store.name
        return Response({
            'success': True,
            'message': f'Login successful. Welcome to {display_name} Partner Portal.',
            'token': str(refresh.access_token),
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'user': {
                'id': user.id,
                'phone': user.phone,
                'name': user.name,
                'role': user.role,
                'tenant_slug': store.tenant.slug,
                'store_code': store.short_code or str(store.id),
            },
            'vendor': {
                'id': vendor.id if vendor else None,
                'name': vendor.name if vendor else (app.business_name if app else 'Partner Account'),
                'contact_person': vendor.contact_person if vendor else (app.owner_name if app else user.name)
            },
            'is_partner': bool(vendor),
            'partner_name': vendor.name if vendor else (app.business_name if app else 'Partner Account'),
            'vendor_id': vendor.id if vendor else None,
            'business_name': vendor.name if vendor else (app.business_name if app else 'Partner Account'),
            'owner_name': vendor.contact_person if vendor else (app.owner_name if app else user.name)
        })


class PartnerAuthLoginWithOTPView(APIView):
    """
    Fallback Partner Login using Mobile Number + OTP, scoped to target store's tenant.
    POST /api/vendors/partner-portal/login-otp/
    Body: {"phone": "8787670623", "otp": "1234", "store_code": "BRS", "tenant": "default"}
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        store, err = resolve_partner_store(request, require_enabled=True, require_store=True)
        if err:
            return err

        phone = _clean_phone_10(request.data.get('phone'))
        otp = str(request.data.get('otp') or '').strip()

        if not phone or len(phone) != 10:
            return Response({'error': 'Please enter a valid 10-digit mobile number.'}, status=status.HTTP_400_BAD_REQUEST)
        if not otp:
            return Response({'error': 'OTP is required.'}, status=status.HTTP_400_BAD_REQUEST)

        attempts_key = f"partner_otp_attempts_{store.tenant_id}_{phone}"
        attempts = cache.get(attempts_key, 0)
        if attempts >= 5:
            cache.delete(f"partner_otp_{store.tenant_id}_{phone}")
            return Response({'error': 'Too many invalid OTP attempts. Please request a new OTP.'}, status=status.HTTP_429_TOO_MANY_REQUESTS)

        cached_otp = cache.get(f"partner_otp_{store.tenant_id}_{phone}")
        is_valid = (cached_otp and cached_otp == otp) or (getattr(settings, 'DEBUG', False) and otp == '1234')

        if not is_valid:
            cache.set(attempts_key, attempts + 1, timeout=600)
            return Response({'error': 'Invalid or expired OTP.'}, status=status.HTTP_400_BAD_REQUEST)
        cache.delete(attempts_key)

        user = User.objects.filter(_phone_variants_q(phone)).first()
        if user and not user.is_active:
            return Response({'error': 'Account is deactivated. Contact Admin.'}, status=status.HTTP_403_FORBIDDEN)
        if _is_protected_non_partner_user(user):
            return Response({'error': 'Staff/Rider accounts cannot log in on Partner Portal.'}, status=status.HTTP_403_FORBIDDEN)
        conflict = _check_user_tenant_conflict(user, store)
        if conflict:
            return conflict

        vendor = Vendor.objects.filter(
            _phone_variants_q(phone),
            tenant_id=store.tenant_id,
            vendor_type='CONSIGNMENT_PARTNER',
        ).first()
        app = PartnerApplication.objects.filter(_phone_variants_q(phone), tenant_id=store.tenant_id).first()
        if not vendor and not app:
            return Response({'error': 'No partner account or application found for this store with this mobile number.'}, status=status.HTTP_404_NOT_FOUND)

        if not user:
            name = (vendor.contact_person or vendor.name) if vendor else (app.owner_name if app else 'Partner')
            user = User(phone=phone, name=name, role='PARTNER', tenant=store.tenant)
            user.set_unusable_password()
            user.save()
        elif not user.tenant_id:
            user.tenant = store.tenant
            user.save(update_fields=['tenant'])

        cache.delete(f"partner_otp_{store.tenant_id}_{phone}")

        if vendor and not vendor.user:
            vendor.user = user
            vendor.save(update_fields=['user'])

        refresh = RefreshToken.for_user(user)
        refresh['role'] = 'PARTNER'
        refresh['tenant_id'] = store.tenant_id

        return Response({
            'success': True,
            'message': 'Login via OTP successful.',
            'token': str(refresh.access_token),
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'user': {
                'id': user.id,
                'phone': user.phone,
                'name': user.name,
                'role': user.role,
                'tenant_slug': store.tenant.slug,
                'store_code': store.short_code or str(store.id),
            },
            'vendor': {
                'id': vendor.id if vendor else None,
                'name': vendor.name if vendor else (app.business_name if app else 'Partner Account'),
                'contact_person': vendor.contact_person if vendor else (app.owner_name if app else user.name)
            },
            'is_partner': bool(vendor),
            'partner_name': vendor.name if vendor else (app.business_name if app else 'Partner Account'),
            'vendor_id': vendor.id if vendor else None,
            'business_name': vendor.name if vendor else (app.business_name if app else 'Partner Account'),
            'owner_name': vendor.contact_person if vendor else (app.owner_name if app else user.name)
        })


class PartnerAuthSetPasswordView(APIView):
    """
    Allows a verified or logged-in partner to set or update their password.
    POST /api/vendors/partner-portal/set-password/
    """
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        password = str(request.data.get('password') or '').strip()
        if len(password) < 6:
            return Response({'error': 'Password must be at least 6 characters long.'}, status=status.HTTP_400_BAD_REQUEST)

        user = None
        tenant_id = None
        if request.user and request.user.is_authenticated:
            if not request.user.is_active:
                return Response({'error': 'Account is deactivated.'}, status=status.HTTP_403_FORBIDDEN)
            if _is_protected_non_partner_user(request.user):
                return Response({'error': 'Staff/Rider accounts cannot change password via Partner Portal.'}, status=status.HTTP_403_FORBIDDEN)
            if getattr(request.user, 'role', '') != 'PARTNER':
                has_partner_link = Vendor.objects.filter(user=request.user, vendor_type='CONSIGNMENT_PARTNER').exists() or PartnerApplication.objects.filter(user=request.user).exists()
                if not has_partner_link:
                    return Response({'error': 'Only registered partner accounts may set a partner password.'}, status=status.HTTP_403_FORBIDDEN)
            user = request.user
            tenant_id = getattr(user, 'tenant_id', None)
        else:
            store, err = resolve_partner_store(request, require_enabled=True, require_store=True)
            if err:
                return err
            tenant_id = store.tenant_id

            phone = _clean_phone_10(request.data.get('phone'))
            if not phone or len(phone) != 10:
                return Response({'error': 'Valid 10-digit phone number is required.'}, status=status.HTTP_400_BAD_REQUEST)
            otp = str(request.data.get('otp') or '').strip()
            cached_otp = cache.get(f"partner_otp_{tenant_id}_{phone}")
            is_verified = (
                bool(cache.get(f"partner_phone_verified_{tenant_id}_{phone}"))
                or (bool(cached_otp) and cached_otp == otp)
                or (getattr(settings, 'DEBUG', False) and otp == '1234')
            )
            if not is_verified:
                return Response({'error': 'Please verify OTP before setting password.'}, status=status.HTTP_400_BAD_REQUEST)
            user = User.objects.filter(_phone_variants_q(phone)).first()
            if user and not user.is_active:
                return Response({'error': 'Account is deactivated.'}, status=status.HTTP_403_FORBIDDEN)
            if _is_protected_non_partner_user(user):
                return Response({'error': 'Staff/Rider accounts cannot reset password via Partner Portal.'}, status=status.HTTP_403_FORBIDDEN)
            conflict = _check_user_tenant_conflict(user, store)
            if conflict:
                return conflict
            if not user:
                has_vendor_or_app = (
                    Vendor.objects.filter(_phone_variants_q(phone), tenant_id=tenant_id, vendor_type='CONSIGNMENT_PARTNER').exists()
                    or PartnerApplication.objects.filter(_phone_variants_q(phone), tenant_id=tenant_id).exists()
                )
                if not has_vendor_or_app:
                    return Response({'error': 'No partner account found for this phone at this store.'}, status=status.HTTP_404_NOT_FOUND)
                user = User.objects.create(phone=phone, role='PARTNER', name='Partner', tenant=store.tenant)
            cache.delete(f"partner_phone_verified_{tenant_id}_{phone}")
            cache.delete(f"partner_otp_{tenant_id}_{phone}")

        user.set_password(password)
        user.save(update_fields=['password'])

        refresh = RefreshToken.for_user(user)
        refresh['role'] = 'PARTNER'
        if tenant_id:
            refresh['tenant_id'] = tenant_id

        return Response({
            'message': 'Password has been set successfully! You can now log in anytime with your phone and password.',
            'token': str(refresh.access_token),
            'access': str(refresh.access_token),
            'refresh': str(refresh)
        })


class PartnerAuthRegisterView(APIView):
    """
    Partner Registration with Mandatory Phone OTP Verification,
    strictly linked to the target store and tenant.
    POST /api/vendors/partner-portal/register/
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        store, err = resolve_partner_store(request, require_enabled=True, require_store=True)
        if err:
            return err

        data = request.data
        phone = _clean_phone_10(data.get('phone'))
        password = str(data.get('password') or '').strip()
        business_name = str(data.get('business_name') or data.get('name') or '').strip()
        owner_name = str(data.get('owner_name') or data.get('contact_person') or '').strip()

        if not phone or len(phone) != 10:
            return Response({'error': 'Valid 10-digit mobile number is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not business_name:
            return Response({'error': 'Business or brand name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not owner_name:
            return Response({'error': 'Owner / Applicant full name is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(password) < 6:
            return Response({'error': 'Please choose a secure password (minimum 6 characters).'}, status=status.HTTP_400_BAD_REQUEST)

        # Enforce OTP verification even in DEBUG (VerifyOTP accepts '1234' in DEBUG)
        is_verified = cache.get(f"partner_phone_verified_{store.tenant_id}_{phone}")
        if not is_verified:
            return Response({'error': 'Phone number has not been verified with OTP. Please click "Verify Phone" first.'}, status=status.HTTP_400_BAD_REQUEST)

        existing_user = User.objects.filter(_phone_variants_q(phone)).first()
        if existing_user:
            if not existing_user.is_active:
                return Response({'error': 'Account is deactivated. Contact Admin.'}, status=status.HTTP_403_FORBIDDEN)
            if _is_protected_non_partner_user(existing_user):
                return Response({'error': 'This mobile number belongs to a Staff/Rider account.'}, status=status.HTTP_403_FORBIDDEN)
            conflict = _check_user_tenant_conflict(existing_user, store)
            if conflict:
                return conflict

        from catalog.models import Category

        with transaction.atomic():
            user = existing_user or User(
                phone=phone,
                name=owner_name,
                email=data.get('email') or None,
                role='PARTNER',
                tenant=store.tenant,
            )
            user.set_password(password)
            user.name = owner_name
            if not _is_protected_non_partner_user(user):
                user.role = 'PARTNER'
            if not user.tenant_id:
                user.tenant = store.tenant
            if data.get('email') and not user.email:
                user.email = data.get('email')
            user.save()

            app = PartnerApplication.objects.create(
                tenant=store.tenant,
                user=user,
                business_name=business_name,
                owner_name=owner_name,
                phone=phone,
                email=data.get('email') or None,
                city=str(data.get('city') or '').strip(),
                address=data.get('address') or '',
                store=store,
                category_names_text=data.get('category_names_text') or '',
                estimated_monthly_turnover=data.get('estimated_monthly_turnover') or '',
                product_description=data.get('product_description') or '',
                bank_name=data.get('bank_name') or '',
                bank_account_number=data.get('bank_account_number') or '',
                bank_ifsc=data.get('bank_ifsc') or '',
                bank_account_holder=data.get('bank_account_holder') or '',
                upi_id=data.get('upi_id') or '',
                gstin=data.get('gstin') or '',
                fssai_license=data.get('fssai_license') or '',
                status='PENDING'
            )

            raw_cat_ids = data.get('selected_categories') or []
            if raw_cat_ids:
                valid_cats = Category.objects.filter(tenant_id=store.tenant_id, id__in=raw_cat_ids)
                app.selected_categories.set(valid_cats)

            cache.delete(f"partner_phone_verified_{store.tenant_id}_{phone}")
            cache.delete(f"partner_otp_{store.tenant_id}_{phone}")

            refresh = RefreshToken.for_user(user)
            refresh['role'] = 'PARTNER'
            refresh['tenant_id'] = store.tenant_id

            return Response({
                'success': True,
                'message': f'Partner application submitted to {store.pos_display_name or store.name}!',
                'application_number': app.application_number,
                'store_code': store.short_code or str(store.id),
                'store_name': store.pos_display_name or store.name,
                'tenant_slug': store.tenant.slug,
                'token': str(refresh.access_token),
                'access': str(refresh.access_token),
                'refresh': str(refresh),
                'user': {
                    'id': user.id,
                    'phone': user.phone,
                    'name': user.name,
                    'role': user.role,
                    'tenant_slug': store.tenant.slug,
                    'store_code': store.short_code or str(store.id),
                },
                'is_partner': False,
                'has_application': True,
                'application_status': app.status
            }, status=status.HTTP_201_CREATED)
