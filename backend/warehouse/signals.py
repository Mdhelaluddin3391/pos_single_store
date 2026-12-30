from django.core.cache import cache
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from .models import Store, DeliveryZone


@receiver([post_save, post_delete], sender=Store)
def invalidate_store_caches(sender, instance, **kwargs):
    keys = ['geofence_active_stores_v1', 'system_has_mega_store_v1', 'system_has_super_store_v1']
    if getattr(instance, 'id', None):
        keys.append(f'pos_default_qr_payload_{instance.id}')
    tid = getattr(instance, 'tenant_id', None)
    if tid:
        keys.extend([
            f'tenant_has_mega_store_v1_{tid}',
            f'tenant_has_super_store_v1_{tid}',
            f'tenant_has_dark_store_v1_{tid}',
        ])
    try:
        cache.delete_many(keys)
    except Exception:
        pass


@receiver([post_save, post_delete], sender=DeliveryZone)
def invalidate_delivery_zone_caches(sender, instance, **kwargs):
    try:
        cache.delete('geofence_active_stores_v1')
    except Exception:
        pass
