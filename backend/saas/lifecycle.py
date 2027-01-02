import gzip
import json
import logging
import os
from datetime import timedelta

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

PURGE_AFTER_DAYS = 180
WARN_BEFORE_DAYS = 15  # Day 165 warning


def _get_backup_dir():
    try:
        from core.backup_service import get_backups_root
        path = os.path.join(str(get_backups_root()), 'purged_tenants')
    except Exception:
        base = getattr(settings, 'BASE_DIR', '/app')
        path = os.path.join(str(base), 'backups', 'purged_tenants')
    os.makedirs(path, exist_ok=True)
    return path


def _last_paid_or_end_dt(sub):
    """Anchor timestamp for counting 6 months (180 days) unpaid/inactive."""
    from saas.models import TenantInvoice

    last_paid = (
        TenantInvoice.objects.filter(tenant_id=sub.tenant_id, status='PAID')
        .order_by('-paid_at', '-id')
        .values_list('paid_at', flat=True)
        .first()
    )
    end_dt = sub.trial_ends_at if (sub.status == 'TRIAL' and sub.trial_ends_at) else sub.current_period_end
    candidates = [dt for dt in (end_dt, sub.paused_at, last_paid) if dt is not None]
    if not candidates:
        return None
    # Measure from when the tenant actually became expired/unpaid
    return end_dt or max(candidates)


def export_tenant_archive_gz(tenant):
    """Save compressed JSON archive snapshot before purging an inactive tenant."""
    from warehouse.models import Store
    from users.models import User
    from saas.models import TenantInvoice

    stamp = timezone.now().strftime('%Y%m%d_%H%M%S')
    out_path = os.path.join(_get_backup_dir(), f'{tenant.slug}_{stamp}.json.gz')
    payload = {
        'archived_at': timezone.now().isoformat(),
        'tenant': {
            'id': tenant.id,
            'name': tenant.name,
            'slug': tenant.slug,
            'legal_name': tenant.legal_name,
            'gstin': tenant.gstin,
            'city': tenant.city,
            'state': tenant.state,
            'owner_phone': tenant.owner_phone,
            'owner_email': tenant.owner_email,
        },
        'stores': list(Store.objects.filter(tenant_id=tenant.id).values('id', 'name', 'short_code', 'store_type', 'address', 'gstin')),
        'users': list(User.objects.filter(tenant_id=tenant.id).values('id', 'name', 'email', 'phone', 'role')),
        'invoices': list(TenantInvoice.objects.filter(tenant_id=tenant.id).values('invoice_number', 'amount', 'currency', 'status', 'billing_cycle', 'paid_at', 'created_at')),
    }
    with gzip.open(out_path, 'wt', encoding='utf-8') as f:
        json.dump(payload, f, cls=DjangoJSONEncoder, indent=2)
    return out_path


def find_inactive_candidates():
    """Return lists of (warning_candidates, purge_candidates) unpaid >= 165d / >= 180d."""
    from saas.models import TenantSubscription, TenantInvoice

    now = timezone.now()
    warn_cutoff = now - timedelta(days=PURGE_AFTER_DAYS - WARN_BEFORE_DAYS)
    purge_cutoff = now - timedelta(days=PURGE_AFTER_DAYS)
    recent_paid_cutoff = now - timedelta(days=PURGE_AFTER_DAYS)

    warnings = []
    purges = []

    subs = (
        TenantSubscription.objects.select_related('tenant', 'plan')
        .exclude(tenant__slug='default')
        .exclude(status='LIFETIME')
        .exclude(billing_cycle='LIFETIME')
    )
    for sub in subs:
        anchor = _last_paid_or_end_dt(sub)
        if not anchor or anchor > warn_cutoff:
            continue
        has_recent_paid = TenantInvoice.objects.filter(
            tenant_id=sub.tenant_id,
            status='PAID',
            paid_at__gte=recent_paid_cutoff,
        ).exists()
        if has_recent_paid:
            continue

        days_unpaid = (now - anchor).days
        if anchor <= purge_cutoff:
            purges.append((sub, days_unpaid))
        else:
            warnings.append((sub, days_unpaid))
    return warnings, purges


def purge_single_tenant(tenant, *, reason='6 months unpaid & inactive', dry_run=True):
    """Safely archive and delete all operational data for an unpaid inactive tenant."""
    from warehouse.models import Store
    from users.models import User
    from saas.models import TenantInvoice, TenantSubscription, TenantPurgeLog
    from saas.notifications import create_platform_event_notification

    if tenant.slug == 'default':
        return {'skipped': True, 'reason': 'Default platform tenant cannot be purged.'}

    store_ids = list(Store.objects.filter(tenant_id=tenant.id).values_list('id', flat=True))
    users_count = User.objects.filter(tenant_id=tenant.id).count()
    sub = TenantSubscription.objects.select_related('plan').filter(tenant_id=tenant.id).first()
    plan_code = sub.plan.code if (sub and sub.plan) else (tenant.license_plan or '')

    counts = {
        'stores': len(store_ids),
        'users': users_count,
        'invoices': TenantInvoice.objects.filter(tenant_id=tenant.id).count(),
    }

    if dry_run:
        return {'dry_run': True, 'tenant': tenant.slug, 'counts': counts}

    backup_path = export_tenant_archive_gz(tenant)

    with transaction.atomic():
        # Delete non-PROTECT tenant-owned child objects via Store deletion cascade
        from orders.models import Order
        from inventory.models import Inventory, InventoryBatch, PurchaseOrder, StoreTransferOrder
        from core.models import StoreExpense

        if store_ids:
            Order.objects.filter(store_id__in=store_ids).delete()
            StoreTransferOrder.objects.filter(source_store_id__in=store_ids).delete()
            StoreTransferOrder.objects.filter(destination_store_id__in=store_ids).delete()
            PurchaseOrder.objects.filter(store_id__in=store_ids).delete()
            InventoryBatch.objects.filter(store_id__in=store_ids).delete()
            Inventory.objects.filter(store_id__in=store_ids).delete()
            StoreExpense.objects.filter(store_id__in=store_ids).delete()
            Store.objects.filter(id__in=store_ids).delete()

        User.objects.filter(tenant_id=tenant.id, is_superuser=False).delete()

        TenantPurgeLog.objects.create(
            tenant_slug=tenant.slug,
            tenant_name=tenant.name,
            plan_code=plan_code,
            reason=reason,
            backup_path=backup_path,
            counts_json=counts,
        )

        create_platform_event_notification(
            tenant=None,
            subscription=None,
            notif_type='TENANT_PURGED',
            severity='INFO',
            title=f'Purged inactive workspace: {tenant.name}',
            message=f'Slug: {tenant.slug}. Reason: {reason}. Archive saved to {backup_path}. Counts: {counts}. TrialClaim hashes retained.',
            dedup_key=f'purged:{tenant.slug}:{timezone.localdate().isoformat()}',
        )

        tenant.delete()

    logger.info(f'[AUTO-PURGE] Purged tenant {tenant.slug} (backup={backup_path})')
    return {'purged': True, 'tenant': tenant.slug, 'backup_path': backup_path, 'counts': counts}


def run_inactive_purge_cycle(*, dry_run=False, send_email=True):
    """Daily lifecycle job: warn at Day 165, archive + purge at Day 180."""
    from saas.notifications import create_platform_event_notification

    warnings, purges = find_inactive_candidates()
    results = {'warnings_sent': 0, 'purged': [], 'dry_run': dry_run}
    now = timezone.now()

    for sub, days_unpaid in warnings:
        if sub.purge_warning_sent_at:
            continue
        days_left = max(0, PURGE_AFTER_DAYS - days_unpaid)
        if dry_run:
            results['warnings_sent'] += 1
            continue
        create_platform_event_notification(
            tenant=sub.tenant,
            subscription=sub,
            notif_type='PURGE_WARNING',
            severity='URGENT',
            title=f'{sub.tenant.name}: Scheduled for data purge in {days_left} days',
            message=f'Unpaid for {days_unpaid} days on {sub.plan.name}. An archive backup will be saved and workspace data purged at Day 180 unless renewed online.',
            dedup_key=f'purge_warn:{sub.tenant_id}:{now.strftime("%Y-%m")}',
            days_left_snapshot=-days_unpaid,
            send_email=send_email,
        )
        sub.purge_warning_sent_at = now
        sub.save(update_fields=['purge_warning_sent_at', 'updated_at'])
        results['warnings_sent'] += 1

    for sub, days_unpaid in purges:
        res = purge_single_tenant(
            sub.tenant,
            reason=f'Unpaid and inactive for {days_unpaid} days (>= {PURGE_AFTER_DAYS} days)',
            dry_run=dry_run,
        )
        results['purged'].append(res)

    return results
