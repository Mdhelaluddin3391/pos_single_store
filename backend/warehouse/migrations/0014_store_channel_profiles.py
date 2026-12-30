import datetime
from decimal import Decimal
from django.db import migrations, models
import django.db.models.deletion


def backfill_store_channel_profiles(apps, schema_editor):
    Store = apps.get_model('warehouse', 'Store')
    DarkStoreOnlineConfig = apps.get_model('warehouse', 'DarkStoreOnlineConfig')
    SuperStorePosConfig = apps.get_model('warehouse', 'SuperStorePosConfig')
    for store in Store.objects.all():
        if store.store_type == 'DARK_STORE':
            DarkStoreOnlineConfig.objects.update_or_create(
                store=store,
                defaults={
                    'delivery_radius_km': store.delivery_radius_km,
                    'opening_time': store.opening_time,
                    'closing_time': store.closing_time,
                    'delivery_status': store.delivery_status,
                    'custom_closed_reason': store.custom_closed_reason,
                    'delivery_fee_per_km': store.delivery_fee_per_km,
                    'handling_fee': store.handling_fee,
                    'surge_fee': store.surge_fee,
                    'is_surge_active': store.is_surge_active,
                    'free_delivery_threshold': store.free_delivery_threshold,
                },
            )
        elif store.store_type in ('SUPER_STORE', 'RETAIL_STORE'):
            SuperStorePosConfig.objects.update_or_create(
                store=store,
                defaults={
                    'pos_display_name': store.pos_display_name or store.name or 'BR STORE',
                    'upi_id': store.upi_id or '',
                    'gstin': store.gstin or '',
                    'support_phone': store.support_phone or '',
                    'support_email': store.support_email or '',
                    'website_url': store.website_url or '',
                    'return_policy_text': store.return_policy_text or '',
                    'pos_loyalty_enabled': bool(store.pos_loyalty_enabled),
                    'min_profit_floor_pct': store.min_profit_floor_pct,
                    'loyalty_require_zero_due': bool(store.loyalty_require_zero_due),
                },
            )


class Migration(migrations.Migration):

    dependencies = [
        ('warehouse', '0013_super_store_type'),
    ]

    operations = [
        migrations.CreateModel(
            name='DarkStoreOnlineConfig',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('delivery_radius_km', models.DecimalField(decimal_places=2, default=Decimal('5.00'), max_digits=5)),
                ('opening_time', models.TimeField(default=datetime.time(6, 0))),
                ('closing_time', models.TimeField(default=datetime.time(22, 0))),
                ('delivery_status', models.CharField(default='AUTO', max_length=30)),
                ('custom_closed_reason', models.TextField(blank=True, null=True)),
                ('delivery_fee_per_km', models.DecimalField(decimal_places=2, default=Decimal('3.00'), max_digits=10)),
                ('handling_fee', models.DecimalField(decimal_places=2, default=Decimal('5.00'), max_digits=10)),
                ('surge_fee', models.DecimalField(decimal_places=2, default=Decimal('10.00'), max_digits=10)),
                ('is_surge_active', models.BooleanField(default=False)),
                ('free_delivery_threshold', models.DecimalField(decimal_places=2, default=Decimal('500.00'), max_digits=10)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('store', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='online_config', to='warehouse.store')),
            ],
            options={
                'db_table': 'warehouse_dark_store_configs',
            },
        ),
        migrations.CreateModel(
            name='SuperStorePosConfig',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('pos_display_name', models.CharField(blank=True, default='BR STORE', max_length=150)),
                ('upi_id', models.CharField(blank=True, default='', max_length=100)),
                ('gstin', models.CharField(blank=True, default='', max_length=20)),
                ('support_phone', models.CharField(blank=True, default='', max_length=30)),
                ('support_email', models.EmailField(blank=True, default='', max_length=254)),
                ('website_url', models.URLField(blank=True, default='')),
                ('return_policy_text', models.TextField(blank=True, default='')),
                ('pos_loyalty_enabled', models.BooleanField(default=True)),
                ('min_profit_floor_pct', models.DecimalField(decimal_places=2, default=Decimal('8.00'), max_digits=5)),
                ('loyalty_require_zero_due', models.BooleanField(default=False)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('store', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='pos_config', to='warehouse.store')),
            ],
            options={
                'db_table': 'warehouse_super_store_configs',
            },
        ),
        migrations.RunPython(backfill_store_channel_profiles, migrations.RunPython.noop),
    ]
