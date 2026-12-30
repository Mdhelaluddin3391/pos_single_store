from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0008_poscustomer_credit_limit'),
    ]

    operations = [
        migrations.AddField(
            model_name='poscustomer',
            name='address',
            field=models.TextField(blank=True, help_text='Customer address or locality', null=True),
        ),
        migrations.AddField(
            model_name='poscustomer',
            name='notes',
            field=models.TextField(blank=True, help_text='Customer notes, references, or payment terms', null=True),
        ),
    ]

