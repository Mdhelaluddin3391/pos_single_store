from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0007_orderitem_settlement_orderitem_vendor_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='poscustomer',
            name='credit_limit',
            field=models.DecimalField(blank=True, decimal_places=2, help_text='Maximum allowed credit limit for Udhar / Pay Later', max_digits=10, null=True),
        ),
    ]

