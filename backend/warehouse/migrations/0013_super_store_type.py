from django.db import migrations, models


def migrate_retail_to_super_store(apps, schema_editor):
    Store = apps.get_model('warehouse', 'Store')
    Store.objects.filter(store_type='RETAIL_STORE').update(store_type='SUPER_STORE')


class Migration(migrations.Migration):

    dependencies = [
        ('warehouse', '0012_store_loyalty_require_zero_due_and_more'),
    ]

    operations = [
        migrations.AlterField(
            model_name='store',
            name='store_type',
            field=models.CharField(
                choices=[
                    ('MEGA_STORE', 'Mega Store (Hub & Procurement Center)'),
                    ('DARK_STORE', 'Dark Store (Online Delivery Only)'),
                    ('SUPER_STORE', 'Super Store (Walk-in & POS Counter Only)'),
                    ('RETAIL_STORE', 'Super Store (Legacy Code)'),
                ],
                default='DARK_STORE',
                help_text='Store operating classification',
                max_length=30,
            ),
        ),
        migrations.RunPython(migrate_retail_to_super_store, migrations.RunPython.noop),
    ]
