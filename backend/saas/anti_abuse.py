import hashlib
import re
from datetime import timedelta
from django.db.models import Q
from django.utils import timezone

DISPOSABLE_EMAIL_DOMAINS = {
    'mailinator.com', 'guerrillamail.com', 'guerrillamail.net', 'tempmail.com',
    'temp-mail.org', '10minutemail.com', 'yopmail.com', 'throwawaymail.com',
    'trashmail.com', 'sharklasers.com', 'getnada.com', 'dispostable.com',
    'maildrop.cc', 'fakeinbox.com', 'mintemail.com', 'mohmal.com', 'emailondeck.com',
    'tmpmail.net', 'tmpmail.org', 'burnermail.io', 'mytemp.email', 'mailnesia.com',
}


def hash_identifier(value):
    clean = (str(value or '').strip().lower())
    if not clean:
        return ''
    return hashlib.sha256(clean.encode('utf-8')).hexdigest()


def normalize_email_for_trial(email):
    """Strip Gmail/Googlemail dots and +aliases so bob.a+1@gmail.com == boba@gmail.com."""
    raw = str(email or '').strip().lower()
    if '@' not in raw:
        return raw, ''
    local, domain = raw.split('@', 1)
    if domain in ('gmail.com', 'googlemail.com'):
        domain = 'gmail.com'
        local = local.split('+', 1)[0].replace('.', '')
    else:
        local = local.split('+', 1)[0]
    return f'{local}@{domain}', domain


def normalize_phone_digits(phone):
    digits = re.sub(r'\D', '', str(phone or ''))
    if len(digits) > 10 and digits.startswith('91'):
        digits = digits[-10:]
    return digits


def normalize_gstin(gstin):
    return re.sub(r'[^A-Z0-9]', '', str(gstin or '').upper())


def check_trial_eligibility(*, email, phone, gstin='', device_id='', ip=''):
    """
    Anti-abuse guard preventing fake/repeat 30-day free trials.
    Returns (ok: bool, error_message: str|None, code: str|None, hashes: dict).
    """
    from saas.models import TrialClaim

    norm_email, domain = normalize_email_for_trial(email)
    if not domain or domain in DISPOSABLE_EMAIL_DOMAINS:
        return (
            False,
            'Disposable or temporary email addresses are not allowed. Please use your business or personal email.',
            'DISPOSABLE_EMAIL',
            {},
        )

    norm_phone = normalize_phone_digits(phone)
    if len(norm_phone) < 10:
        return False, 'Please enter a valid 10-digit mobile number.', 'INVALID_PHONE', {}

    norm_gstin = normalize_gstin(gstin)
    clean_device = str(device_id or '').strip()

    email_h = hash_identifier(norm_email)
    phone_h = hash_identifier(norm_phone)
    gstin_h = hash_identifier(norm_gstin) if len(norm_gstin) >= 10 else ''
    device_h = hash_identifier(clean_device) if len(clean_device) >= 8 else ''

    hashes = {
        'email_hash': email_h,
        'phone_hash': phone_h,
        'gstin_hash': gstin_h,
        'device_hash': device_h,
    }

    q = Q(email_hash=email_h) | Q(phone_hash=phone_h)
    if gstin_h:
        q |= Q(gstin_hash=gstin_h)
    if device_h:
        q |= Q(device_hash=device_h)

    existing = TrialClaim.objects.filter(q).first()
    if existing:
        reason = 'this device, mobile number, email, or GSTIN'
        if existing.device_hash and device_h and existing.device_hash == device_h:
            reason = 'this computer / device'
        elif existing.gstin_hash and gstin_h and existing.gstin_hash == gstin_h:
            reason = 'this GSTIN'
        elif existing.phone_hash and existing.phone_hash == phone_h:
            reason = 'this mobile number'
        elif existing.email_hash and existing.email_hash == email_h:
            reason = 'this email address'
        return (
            False,
            f'A free trial has already been claimed using {reason}. Please sign in to your existing account or subscribe directly.',
            'TRIAL_ALREADY_USED',
            hashes,
        )

    # IP burst rate limit (max 3 trial signups / 24h from same IP)
    clean_ip = str(ip or '').strip()
    if clean_ip and clean_ip not in ('127.0.0.1', '::1'):
        since = timezone.now() - timedelta(hours=24)
        ip_count = TrialClaim.objects.filter(signup_ip=clean_ip, created_at__gte=since).count()
        if ip_count >= 3:
            return (
                False,
                'Too many trial signups from this network today. Please contact support or try again tomorrow.',
                'TRIAL_RATE_LIMITED',
                hashes,
            )

    return True, None, None, hashes
