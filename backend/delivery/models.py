from django.db import models
from django.conf import settings
from orders.models import Package

class RiderProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='rider_profile')
    is_online = models.BooleanField(default=False)
    current_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    current_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['is_online'], name='rider_online_idx'),
        ]

    def __str__(self):
        return f"Rider {self.user.name or self.user.phone}"

class Delivery(models.Model):
    STATUS_CHOICES = (
        ('ASSIGNED', 'Assigned'),
        ('AT_STORE', 'At Store'),
        ('OUT_FOR_DELIVERY', 'Out for Delivery'),
        ('DELIVERED', 'Delivered'),
        ('FAILED', 'Failed'),
    )
    package = models.OneToOneField(Package, on_delete=models.CASCADE, related_name='delivery')
    rider = models.ForeignKey(RiderProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='deliveries')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ASSIGNED')
    otp = models.CharField(max_length=4, blank=True) # OTP for customer verification
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['rider', 'status', 'delivered_at'], name='deliv_rider_st_dt_idx'),
            models.Index(fields=['status'], name='deliv_status_idx'),
        ]
    
    def __str__(self):
        return f"Delivery for {self.package.barcode} by {self.rider}"
