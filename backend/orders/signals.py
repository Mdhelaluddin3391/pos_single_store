from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from .models import Order

@receiver(post_save, sender=Order)
def sync_order_state_on_save(sender, instance, created, **kwargs):
    if created:
        return
        
    status = instance.status
    # If order is completed/delivered or out for delivery, ensure pick task is completed
    if status in ['DELIVERED', 'COMPLETED', 'OUT_FOR_DELIVERY', 'PACKING']:
        try:
            pt = getattr(instance, 'pick_task', None)
            if pt and pt.status not in ['COMPLETED', 'CANCELLED']:
                pt.status = 'COMPLETED'
                if not pt.completed_at:
                    pt.completed_at = timezone.now()
                pt.save(update_fields=['status', 'completed_at'])
        except Exception:
            pass
            
        if status in ['DELIVERED', 'COMPLETED']:
            try:
                for pkg in instance.packages.all():
                    changed = False
                    if pkg.status != 'DISPATCHED':
                        pkg.status = 'DISPATCHED'
                        changed = True
                    if pkg.staging_bin_barcode:
                        pkg.staging_bin_barcode = None
                        changed = True
                    if changed:
                        pkg.save(update_fields=['status', 'staging_bin_barcode'])
            except Exception:
                pass
                
    elif status in ['CANCELLED', 'RETURNED', 'FAILED']:
        try:
            pt = getattr(instance, 'pick_task', None)
            if pt and pt.status not in ['COMPLETED', 'CANCELLED']:
                pt.status = 'CANCELLED'
                pt.save(update_fields=['status'])
        except Exception:
            pass
            
        try:
            for pkg in instance.packages.all():
                if pkg.staging_bin_barcode:
                    pkg.staging_bin_barcode = None
                    pkg.save(update_fields=['staging_bin_barcode'])
        except Exception:
            pass
