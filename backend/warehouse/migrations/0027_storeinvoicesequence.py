from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('warehouse', '0026_tenant_business_address_tenant_business_type_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='StoreInvoiceSequence',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('channel', models.CharField(default='POS', max_length=8)),
                ('period', models.CharField(max_length=8)),
                ('last_seq', models.PositiveIntegerField(default=0)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('store', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='invoice_sequences', to='warehouse.store')),
            ],
            options={
                'constraints': [
                    models.UniqueConstraint(fields=('store', 'channel', 'period'), name='uniq_store_inv_seq_period'),
                ],
            },
        ),
    ]
