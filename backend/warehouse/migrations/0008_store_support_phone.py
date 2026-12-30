# Generated for ExiDash Customer Support Helpline configuration on bills

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('warehouse', '0007_store_upi_id'),
    ]

    operations = [
        migrations.AddField(
            model_name='store',
            name='support_phone',
            field=models.CharField(blank=True, default='', help_text='Customer Support Helpline Phone Number printed on receipts', max_length=30, null=True),
        ),
    ]

