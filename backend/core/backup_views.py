"""Admin API views for automatic backup status, on-demand backup run, and local store backup download."""
from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.backup_service import (
    export_store_backup_gz_bytes,
    get_backup_status_summary,
    run_full_postgres_backup,
)
from core.utils.stores import is_global_admin, resolve_authorized_store_id

BACKUP_ALLOWED_ROLES = {'ADMIN', 'CEO', 'MANAGER'}


def _can_manage_backups(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    return bool(getattr(user, 'is_superuser', False) or str(getattr(user, 'role', '')).upper() in BACKUP_ALLOWED_ROLES)


class BackupStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _can_manage_backups(request.user):
            return Response({'error': 'Only Store Owner / Admin / Manager can view backups.'}, status=status.HTTP_403_FORBIDDEN)
        from warehouse.models import Store
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=store_id).first()
        summary = get_backup_status_summary(store=store)
        if not is_global_admin(request.user):
            # Never expose global multi-tenant server filesystem paths or disk stats to tenant users
            for k in ('postgres_backup', 'latest_server_backup', 'server_db_backup_count', 'total_db_backup_bytes', 'free_disk_mb', 'backups_root'):
                summary.pop(k, None)
        return Response(summary)


class BackupDownloadView(APIView):
    """Download a complete compressed JSON.GZ backup of the authenticated store to the local PC."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not _can_manage_backups(request.user):
            return Response({'error': 'Only Store Owner / Admin / Manager can download store backups.'}, status=status.HTTP_403_FORBIDDEN)
        from warehouse.models import Store
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)

        filename, gz_bytes, counts = export_store_backup_gz_bytes(store, save_copy=True)
        resp = HttpResponse(gz_bytes, content_type='application/gzip')
        resp['Content-Disposition'] = f'attachment; filename="{filename}"'
        resp['X-Backup-Filename'] = filename
        resp['X-Backup-Records'] = str(sum(counts.values()))
        return resp


class BackupRunNowView(APIView):
    """Trigger an immediate server-side backup snapshot (full pg_dump + store snapshot)."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _can_manage_backups(request.user):
            return Response({'error': 'Only Store Owner / Admin / Manager can trigger backups.'}, status=status.HTTP_403_FORBIDDEN)
        from warehouse.models import Store
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)

        filename, gz_bytes, counts = export_store_backup_gz_bytes(store, save_copy=True)
        pg_info = None
        pg_error = None
        is_platform = is_global_admin(request.user)
        if is_platform:
            try:
                pg_info = run_full_postgres_backup()
            except Exception as exc:
                pg_error = str(exc)

        summary = get_backup_status_summary(store=store)
        if not is_platform:
            for k in ('postgres_backup', 'latest_server_backup', 'server_db_backup_count', 'total_db_backup_bytes', 'free_disk_mb', 'backups_root'):
                summary.pop(k, None)

        return Response({
            'status': 'completed',
            'store_snapshot': {
                'filename': filename,
                'size_bytes': len(gz_bytes),
                'counts': counts,
            },
            'postgres_backup': pg_info if is_platform else None,
            'postgres_warning': pg_error if is_platform else None,
            'summary': summary,
        })
