"""Bulletproof Automatic & On-Demand Database Backup Service for ExiDash Single-Store POS."""
import gzip
import json
import logging
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone

logger = logging.getLogger(__name__)

BACKUP_RETENTION_DAYS = int(os.environ.get('DB_BACKUP_RETENTION_DAYS', '7') or '7')
BACKUP_MAX_FILES = int(os.environ.get('DB_BACKUP_MAX_FILES', '7') or '7')
BACKUP_MAX_TOTAL_MB = int(os.environ.get('DB_BACKUP_MAX_TOTAL_MB', '512') or '512')
BACKUP_MIN_FREE_DISK_MB = int(os.environ.get('DB_BACKUP_MIN_FREE_DISK_MB', '300') or '300')
STORE_BACKUP_MAX_FILES = int(os.environ.get('DB_STORE_BACKUP_MAX_FILES', '3') or '3')
STORE_BACKUP_MAX_TOTAL_MB = int(os.environ.get('DB_STORE_BACKUP_MAX_TOTAL_MB', '256') or '256')


def get_backups_root() -> Path:
    root = Path(os.environ.get('DB_BACKUP_DIR') or (Path(settings.BASE_DIR) / 'backups'))
    (root / 'db').mkdir(parents=True, exist_ok=True)
    (root / 'stores').mkdir(parents=True, exist_ok=True)
    return root


def _cleanup_stale_tmps(folder: Path) -> None:
    """Remove any leftover .tmp files from interrupted backups."""
    if not folder.exists():
        return
    cutoff = timezone.now().timestamp() - 1800
    for p in folder.iterdir():
        if p.is_file() and p.name.endswith('.tmp'):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
            except OSError:
                pass


def _prune_old_files(
    folder: Path,
    keep_days: int = BACKUP_RETENTION_DAYS,
    max_files: int = BACKUP_MAX_FILES,
    max_total_mb: int = BACKUP_MAX_TOTAL_MB,
) -> int:
    """Strict disk safety: always keep the newest backup, delete oldest beyond count, age, or MB cap."""
    removed = 0
    if not folder.exists():
        return 0
    _cleanup_stale_tmps(folder)
    files = sorted(
        [p for p in folder.iterdir() if p.is_file() and (p.name.endswith('.gz') or p.name.endswith('.dump'))],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    cutoff_ts = timezone.now().timestamp() - (max(1, keep_days) * 86400)
    max_bytes = max(16, int(max_total_mb)) * 1024 * 1024
    running_bytes = 0
    for idx, f in enumerate(files):
        try:
            fsize = f.stat().st_size
            # Never delete idx == 0 (the newest valid backup)
            too_many = idx >= max(1, max_files)
            too_old = idx > 0 and f.stat().st_mtime < cutoff_ts
            over_quota = idx > 0 and (running_bytes + fsize) > max_bytes
            if too_many or too_old or over_quota:
                f.unlink(missing_ok=True)
                removed += 1
            else:
                running_bytes += fsize
        except OSError:
            pass
    return removed


def _disk_free_mb(path: Path) -> int:
    try:
        return int(shutil.disk_usage(str(path)).free // (1024 * 1024))
    except OSError:
        return 99999


def run_full_postgres_backup() -> dict:
    """Run atomic non-blocking PostgreSQL pg_dump (gzipped SQL) with strict disk cap & overlap lock."""
    from django.core.cache import cache

    lock_key = 'lock:exidash_full_pg_backup'
    if not cache.add(lock_key, '1', timeout=600):
        raise RuntimeError("A database backup is already running. Please wait a moment.")

    db_dir = get_backups_root() / 'db'
    db_cfg = settings.DATABASES.get('default', {})
    stamp = timezone.localtime(timezone.now()).strftime('%Y%m%d_%H%M%S')
    out_file = db_dir / f"exidash_db_{stamp}.sql.gz"
    tmp_file = db_dir / f".exidash_db_{stamp}.sql.gz.tmp"

    try:
        # Pre-flight disk check: reclaim space first if disk is tight; abort safely if critically low
        if _disk_free_mb(db_dir) < BACKUP_MIN_FREE_DISK_MB:
            _prune_old_files(db_dir, keep_days=1, max_files=1, max_total_mb=BACKUP_MAX_TOTAL_MB)
        free_mb = _disk_free_mb(db_dir)
        if free_mb < BACKUP_MIN_FREE_DISK_MB:
            raise RuntimeError(
                f"Low server disk space ({free_mb} MB free < {BACKUP_MIN_FREE_DISK_MB} MB required). Backup skipped to protect server."
            )

        pg_dump_bin = shutil.which('pg_dump')
        if not pg_dump_bin:
            raise RuntimeError("pg_dump binary is not installed in this container.")

        env = os.environ.copy()
        if db_cfg.get('PASSWORD'):
            env['PGPASSWORD'] = str(db_cfg['PASSWORD'])

        cmd = [
            pg_dump_bin,
            '-h', str(db_cfg.get('HOST') or 'postgres'),
            '-p', str(db_cfg.get('PORT') or '5432'),
            '-U', str(db_cfg.get('USER') or 'qd_user'),
            '-d', str(db_cfg.get('NAME') or 'exidash_db'),
            '--no-owner',
            '--no-privileges',
        ]

        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        with gzip.open(tmp_file, 'wb', compresslevel=6) as gz_out:
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                gz_out.write(chunk)
        _, stderr_bytes = proc.communicate(timeout=300)
        if proc.returncode != 0:
            err_msg = (stderr_bytes or b'').decode('utf-8', errors='replace').strip()
            tmp_file.unlink(missing_ok=True)
            raise RuntimeError(f"pg_dump failed (exit {proc.returncode}): {err_msg}")
        tmp_file.replace(out_file)

        pruned = _prune_old_files(
            db_dir,
            keep_days=BACKUP_RETENTION_DAYS,
            max_files=BACKUP_MAX_FILES,
            max_total_mb=BACKUP_MAX_TOTAL_MB,
        )
        size_bytes = out_file.stat().st_size
        logger.info(f"[AUTO-BACKUP] PostgreSQL backup saved: {out_file.name} ({size_bytes} bytes), pruned={pruned}")
        return {
            'filename': out_file.name,
            'path': str(out_file),
            'size_bytes': size_bytes,
            'created_at': timezone.localtime(timezone.now()).isoformat(),
            'pruned_old': pruned,
            'free_disk_mb': _disk_free_mb(db_dir),
        }
    except Exception:
        tmp_file.unlink(missing_ok=True)
        raise
    finally:
        cache.delete(lock_key)


def _safe_values(qs, fields: list[str] | None = None, limit: int = 50000) -> list[dict]:
    try:
        return list((qs.values(*fields) if fields else qs.values())[:limit])
    except Exception as exc:
        logger.warning(f"[STORE-BACKUP] Skipped queryset export: {exc}")
        return []


def build_store_backup_payload(store) -> dict:
    """Build a complete tenant-isolated JSON snapshot of a single store's business data."""
    from accounting.models import Account, JournalEntry, JournalLine, ProductBarcode
    from catalog.models import Brand, Category, Product, StoreProduct
    from core.models import ExpenseCategory, StoreExpense
    from inventory.models import Inventory, InventoryBatch
    from orders.models import (
        Order,
        OrderItem,
        OrderPayment,
        POSShift,
        PayLaterLedger,
        PosCustomer,
        PosTerminal,
        ShiftTransaction,
    )
    from pos.models import PosItem, PosItemBatch
    from users.models import User
    from vendors.models import Vendor, VendorSettlement

    tid = store.tenant_id
    sid = store.id

    store_meta = {
        'id': store.id,
        'name': store.name,
        'pos_display_name': getattr(store, 'pos_display_name', ''),
        'short_code': getattr(store, 'short_code', ''),
        'business_profile': getattr(store, 'business_profile', ''),
        'gstin': getattr(store, 'gstin', ''),
        'upi_id': getattr(store, 'upi_id', ''),
        'address': getattr(store, 'address', ''),
        'support_phone': getattr(store, 'support_phone', ''),
        'support_email': getattr(store, 'support_email', ''),
        'terminal_config': getattr(store, 'terminal_config', {}),
    }

    orders_qs = Order.objects.filter(store_id=sid).order_by('-id')
    order_ids = list(orders_qs.values_list('id', flat=True)[:25000])
    shifts_qs = POSShift.objects.filter(store_id=sid).order_by('-id')
    shift_ids = list(shifts_qs.values_list('id', flat=True)[:5000])
    journals_qs = (
        JournalEntry.objects.filter(tenant_id=tid).order_by('-id')
        if tid
        else JournalEntry.objects.all().order_by('-id')
    )
    journal_ids = list(journals_qs.values_list('id', flat=True)[:15000])

    data = {
        'schema_version': '1.0',
        'exported_at': timezone.localtime(timezone.now()).isoformat(),
        'store': store_meta,
        'staff': _safe_values(
            User.objects.filter(store_id=sid).order_by('id'),
            ['id', 'name', 'email', 'phone', 'role', 'designation', 'is_active'],
        ),
        'terminals': _safe_values(PosTerminal.objects.filter(store_id=sid).order_by('id')),
        'categories': _safe_values(
            Category.objects.filter(tenant_id=tid).order_by('id') if tid else Category.objects.all().order_by('id')
        ),
        'brands': _safe_values(
            Brand.objects.filter(tenant_id=tid).order_by('id') if tid else Brand.objects.all().order_by('id')
        ),
        'products': _safe_values(
            Product.objects.filter(tenant_id=tid).order_by('id') if tid else Product.objects.all().order_by('id')
        ),
        'store_products': _safe_values(StoreProduct.objects.filter(store_id=sid).order_by('id')),
        'pos_items': _safe_values(PosItem.objects.filter(store_id=sid).order_by('id')),
        'pos_item_batches': _safe_values(PosItemBatch.objects.filter(pos_item__store_id=sid).order_by('id')),
        'extra_barcodes': _safe_values(ProductBarcode.objects.filter(store_id=sid).order_by('id')),
        'inventory': _safe_values(Inventory.objects.filter(store_id=sid).order_by('id')),
        'inventory_batches': _safe_values(
            InventoryBatch.objects.filter(tenant_id=tid).order_by('id')
            if tid
            else InventoryBatch.objects.all().order_by('id')
        ),
        'vendors': _safe_values(
            Vendor.objects.filter(tenant_id=tid).order_by('id') if tid else Vendor.objects.all().order_by('id')
        ),
        'vendor_settlements': _safe_values(
            VendorSettlement.objects.filter(tenant_id=tid).order_by('-id')
            if tid
            else VendorSettlement.objects.all().order_by('-id')
        ),
        'customers': _safe_values(
            PosCustomer.objects.filter(tenant_id=tid).order_by('id') if tid else PosCustomer.objects.all().order_by('id')
        ),
        'customer_ledger': _safe_values(
            PayLaterLedger.objects.filter(customer__tenant_id=tid).order_by('-id')
            if tid
            else PayLaterLedger.objects.all().order_by('-id')
        ),
        'orders': _safe_values(orders_qs, limit=25000),
        'order_items': _safe_values(OrderItem.objects.filter(order_id__in=order_ids).order_by('id'), limit=100000),
        'order_payments': _safe_values(OrderPayment.objects.filter(order_id__in=order_ids).order_by('id'), limit=50000),
        'shifts': _safe_values(shifts_qs, limit=5000),
        'shift_transactions': _safe_values(
            ShiftTransaction.objects.filter(shift_id__in=shift_ids).order_by('-id'), limit=25000
        ),
        'expense_categories': _safe_values(
            ExpenseCategory.objects.filter(tenant_id=tid).order_by('id')
            if tid
            else ExpenseCategory.objects.all().order_by('id')
        ),
        'expenses': _safe_values(StoreExpense.objects.filter(store_id=sid).order_by('-id'), limit=10000),
        'accounts': _safe_values(
            Account.objects.filter(tenant_id=tid).order_by('code') if tid else Account.objects.all().order_by('code')
        ),
        'journal_entries': _safe_values(journals_qs, limit=15000),
        'journal_lines': _safe_values(
            JournalLine.objects.filter(journal_id__in=journal_ids).order_by('id'), limit=60000
        ),
    }

    data['counts'] = {
        k: len(v) for k, v in data.items() if isinstance(v, list)
    }
    return data


def export_store_backup_gz_bytes(store, save_copy: bool = True) -> tuple[str, bytes, dict]:
    """Generate compressed .json.gz snapshot of a store and optionally save a server-side copy."""
    payload = build_store_backup_payload(store)
    raw_json = json.dumps(payload, cls=DjangoJSONEncoder, ensure_ascii=False).encode('utf-8')
    gz_bytes = gzip.compress(raw_json, compresslevel=6)

    slug = (store.short_code or f'store_{store.id}').strip().lower().replace(' ', '_')
    stamp = timezone.localtime(timezone.now()).strftime('%Y%m%d_%H%M%S')
    filename = f"finovapos_{slug}_backup_{stamp}.json.gz"

    if save_copy:
        sdir = get_backups_root() / 'stores' / str(store.id)
        sdir.mkdir(parents=True, exist_ok=True)
        out_path = sdir / filename
        out_path.write_bytes(gz_bytes)
        _prune_old_files(
            sdir,
            keep_days=BACKUP_RETENTION_DAYS,
            max_files=STORE_BACKUP_MAX_FILES,
            max_total_mb=STORE_BACKUP_MAX_TOTAL_MB,
        )

    return filename, gz_bytes, payload['counts']


def get_backup_status_summary(store=None) -> dict:
    """Return latest automatic server DB backup + store snapshot metadata."""
    root = get_backups_root()
    db_dir = root / 'db'
    db_files = sorted(
        [p for p in db_dir.iterdir() if p.is_file() and p.name.endswith('.sql.gz')],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    ) if db_dir.exists() else []
    total_db_bytes = sum(p.stat().st_size for p in db_files)

    latest_db = None
    if db_files:
        f = db_files[0]
        st = f.stat()
        latest_db = {
            'filename': f.name,
            'size_bytes': st.st_size,
            'created_at': datetime.fromtimestamp(st.st_mtime, tz=timezone.get_current_timezone()).isoformat(),
        }

    store_snaps = []
    if store is not None:
        sdir = root / 'stores' / str(store.id)
        if sdir.exists():
            for p in sorted(
                [x for x in sdir.iterdir() if x.is_file() and x.name.endswith('.json.gz')],
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )[:10]:
                st = p.stat()
                store_snaps.append({
                    'filename': p.name,
                    'size_bytes': st.st_size,
                    'created_at': datetime.fromtimestamp(st.st_mtime, tz=timezone.get_current_timezone()).isoformat(),
                })

    return {
        'auto_schedule': 'Daily 02:30 AM IST',
        'retention_days': BACKUP_RETENTION_DAYS,
        'max_files': BACKUP_MAX_FILES,
        'max_total_mb': BACKUP_MAX_TOTAL_MB,
        'total_db_backup_bytes': total_db_bytes,
        'free_disk_mb': _disk_free_mb(db_dir),
        'server_db_backup_count': len(db_files),
        'latest_server_backup': latest_db,
        'store_snapshots': store_snaps,
    }
