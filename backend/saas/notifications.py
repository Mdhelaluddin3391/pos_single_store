import logging
from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

logger = logging.getLogger(__name__)


def _tenant_owner_contact(tenant):
    from users.models import User
    owner = (
        User.objects.filter(tenant_id=tenant.id, role='ADMIN')
        .order_by('id')
        .only('name', 'phone', 'email')
        .first()
    )
    if not owner:
        return '', '', ''
    return (owner.name or '').strip(), (owner.phone or '').strip(), (owner.email or '').strip()


def _try_send_alert_email(subject, body, recipients):
    """Best-effort SMTP email only when SMTP backend is configured in .env."""
    backend = (getattr(settings, 'EMAIL_BACKEND', '') or '').lower()
    if 'smtp' not in backend:
        return False
    clean_recipients = [r.strip() for r in recipients if r and '@' in r]
    if not clean_recipients:
        return False
    from_email = (getattr(settings, 'DEFAULT_FROM_EMAIL', '') or getattr(settings, 'EMAIL_HOST_USER', '') or 'noreply@exidash.com').strip()
    try:
        send_mail(subject, body, from_email, clean_recipients, fail_silently=True)
        return True
    except Exception as exc:
        logger.warning(f'SaaS alert email failed: {exc}')
        return False


def create_platform_event_notification(
    *,
    tenant=None,
    subscription=None,
    notif_type,
    severity='INFO',
    title,
    message='',
    dedup_key=None,
    days_left_snapshot=None,
    initial_status='UNREAD',
    send_email=False,
):
    from saas.models import PlatformNotification

    if dedup_key and PlatformNotification.objects.filter(dedup_key=dedup_key).exists():
        return None

    name, phone, email = _tenant_owner_contact(tenant) if tenant else ('', '', '')
    notif = PlatformNotification.objects.create(
        tenant=tenant,
        subscription=subscription,
        notif_type=notif_type,
        severity=severity,
        title=title[:180],
        message=message,
        contact_name=name[:120],
        contact_phone=phone[:32],
        contact_email=email[:160],
        days_left_snapshot=days_left_snapshot,
        dedup_key=dedup_key,
        status=initial_status,
    )

    if send_email:
        platform_email = (getattr(settings, 'PLATFORM_ALERT_EMAIL', '') or '').strip()
        if platform_email:
            sent = _try_send_alert_email(
                f'[ExiDash HQ] {title}',
                f'{message}\n\nContact: {name} | Phone: {phone} | Email: {email}',
                [platform_email],
            )
            if sent:
                notif.email_sent = True
                notif.save(update_fields=['email_sent'])
    return notif


def send_tenant_welcome_download_email(tenant, subscription, *, owner_email='', owner_name='', trigger='SIGNUP'):
    """
    Send welcome / activation email with direct download links (Windows, Linux, Android Tablet & Mobile APKs)
    tailored to the tenant's active plan. Runs best-effort when SMTP is configured in backend/.env.
    """
    from saas.models import PlatformWebsiteConfig

    if not owner_email:
        _, _, owner_email = _tenant_owner_contact(tenant)
    if not owner_name:
        owner_name, _, _ = _tenant_owner_contact(tenant)
    if not owner_email or '@' not in owner_email:
        return False

    cfg = PlatformWebsiteConfig.get_solo()
    site_url = (getattr(settings, 'SITE_URL', '') or 'https://exidash.feroxtimes.com').strip().rstrip('/')
    download_page = f'{site_url}/download'
    plan = getattr(subscription, 'plan', None)
    plan_name = plan.name if plan else 'ExiDash Retail POS'
    billing_url = f'{site_url}/billing?tenant={tenant.slug}' if getattr(tenant, 'slug', '') else f'{site_url}/billing'

    lines = [
        f'Hello {owner_name or "there"},',
        '',
        f'Your ExiDash Single-Store Retail POS workspace "{tenant.name}" is now active on the {plan_name} plan ({trigger.title()}).',
        f'Billing & Subscription Portal: {billing_url}',
        f'Download apps (Windows / Linux / Android Store App): {download_page}',
        '',
        'Included apps for your store:',
    ]
    if cfg.download_windows_url:
        lines.append(f'- Windows Desktop POS (.exe): {cfg.download_windows_url}')
    if cfg.download_linux_url:
        lines.append(f'- Linux Desktop POS (.AppImage / binary): {cfg.download_linux_url}')
    if cfg.download_linux_deb_url:
        lines.append(f'- Linux Desktop POS (.deb): {cfg.download_linux_deb_url}')
    if cfg.download_android_store_url:
        lines.append(f'- Android Store Companion App (.apk): {cfg.download_android_store_url}')
    lines.extend([
        '',
        'Thank you for choosing ExiDash.',
    ])
    subject = f'Welcome to ExiDash — Download Links for {tenant.name}' if trigger == 'SIGNUP' else f'Payment Received — {plan_name} Active for {tenant.name}'
    return _try_send_alert_email(subject, '\n'.join(lines), [owner_email])


def sync_subscription_expiry_notifications(*, send_email=True):
    """
    Scan all tenants and create deduplicated PlatformNotifications at 7d, 3d, 1d, and Expired
    so ExiDash Company Owners can call customers before their 1-month free trial or plan expires.
    """
    from saas.entitlements import compute_subscription_timing, get_tenant_subscription
    from warehouse.models import Tenant

    today = timezone.localdate()
    created_count = 0
    tenants = Tenant.objects.filter(is_active=True).exclude(slug='default').order_by('id')

    for tenant in tenants:
        sub = get_tenant_subscription(tenant.id, auto_create=False)
        if not sub or sub.status in ('SUSPENDED', 'LIFETIME') or getattr(sub.plan, 'is_lifetime', False):
            continue

        timing = compute_subscription_timing(sub)
        if timing.get('is_lifetime'):
            continue
        days_left = timing['days_left']
        if days_left is None:
            continue

        is_trial = sub.status == 'TRIAL'
        prefix = 'TRIAL' if is_trial else 'PLAN'
        label = 'free trial' if is_trial else 'subscription plan'
        end_str = timezone.localtime(timing['end_dt']).strftime('%d %b %Y') if timing['end_dt'] else '-'
        owner_name, owner_phone, owner_email = _tenant_owner_contact(tenant)

        notif_type = None
        severity = 'INFO'
        title = ''
        msg = ''
        initial_status = 'CALL_PENDING'

        if days_left < 0:
            notif_type = f'{prefix}_EXPIRED'
            severity = 'URGENT'
            title = f'{tenant.name}: {label.capitalize()} expired ({abs(days_left)}d ago)'
            msg = f'Workspace "{tenant.name}" on {sub.plan.name} expired on {end_str}. Workspace is locked until payment is received. Please call {owner_name or "owner"} ({owner_phone or owner_email or "no contact"}).'
            if sub.status == 'ACTIVE':
                sub.status = 'PAST_DUE'
                sub.save(update_fields=['status', 'updated_at'])
        elif days_left <= 1:
            notif_type = f'{prefix}_EXPIRING_1D'
            severity = 'URGENT'
            when_str = 'today' if days_left == 0 else 'tomorrow'
            title = f'{tenant.name}: {label.capitalize()} ends {when_str}'
            msg = f'Call {owner_name or "owner"} ({owner_phone or owner_email or "no contact"}) right away — {sub.plan.name} {label} ends on {end_str}.'
        elif days_left <= 3:
            notif_type = f'{prefix}_EXPIRING_3D'
            severity = 'WARNING'
            title = f'{tenant.name}: {days_left} days left on {label}'
            msg = f'{sub.plan.name} {label} ends on {end_str}. Follow up by phone with {owner_name or "owner"} ({owner_phone or owner_email or "no contact"}) to assist with payment.'
        elif days_left <= 7:
            notif_type = f'{prefix}_EXPIRING_7D'
            severity = 'WARNING'
            title = f'{tenant.name}: {days_left} days left on {label}'
            msg = f'{sub.plan.name} {label} ends on {end_str}. Good time to call {owner_name or "owner"} ({owner_phone or owner_email or "no contact"}) and confirm renewal.'

        if not notif_type:
            continue

        dedup_key = f'expiry:{tenant.id}:{notif_type}:{timing["end_dt"].date().isoformat()}'
        created = create_platform_event_notification(
            tenant=tenant,
            subscription=sub,
            notif_type=notif_type,
            severity=severity,
            title=title,
            message=msg,
            dedup_key=dedup_key,
            days_left_snapshot=days_left,
            initial_status=initial_status,
            send_email=send_email,
        )
        if created:
            created_count += 1
            sub.last_alert_at = timezone.now()
            sub.save(update_fields=['last_alert_at'])

            # Optional courtesy email to customer when SMTP is configured
            if send_email and owner_email:
                _try_send_alert_email(
                    f'ExiDash reminder: {title}',
                    f'Hello {owner_name or "there"},\n\n'
                    f'Your ExiDash {label} for "{tenant.name}" ({sub.plan.name}) ends on {end_str}.\n'
                    f'No amount was auto-charged during your trial. To keep your workspace active without interruption, '
                    f'sign in and open Settings → Plan & billing to pay via UPI, Card, or international Stripe.\n\n'
                    f'— Team ExiDash',
                    [owner_email],
                )

    return created_count
