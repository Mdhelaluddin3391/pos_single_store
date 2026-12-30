# Generated manually for ExiDash POS Dynamic UPI QR support

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('warehouse', '0006_alter_store_return_policy_text'),
    ]

    operations = [
        migrations.AddField(
            model_name='store',
            name='upi_id',
            field=models.CharField(blank=True, default='', help_text='Store UPI ID / VPA for dynamic POS QR code payments (e.g. merchant@icici / 9876543210@paytm)', max_length=100, null=True),
        ),
    ]
