import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0027_order_counter_name_order_pos_shift_and_more'),
        ('warehouse', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='PosTerminal',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('terminal_id', models.CharField(db_index=True, help_text='Unique terminal code per store (e.g. POS-001)', max_length=24)),
                ('code', models.CharField(blank=True, default='', help_text='Short counter code (e.g. C01)', max_length=12)),
                ('name', models.CharField(help_text='Display name (e.g. Counter 1, Express Till)', max_length=50)),
                ('register_label', models.CharField(blank=True, default='', help_text='Optional register label (e.g. Register 01)', max_length=50)),
                ('lock_to_assigned_cashier', models.BooleanField(default=False, help_text='If enabled, only assigned cashier (or Admin/Manager) can bill on this counter')),
                ('invoice_prefix_override', models.CharField(blank=True, default='', help_text='Optional invoice prefix override (e.g. BR-C01)', max_length=24)),
                ('is_active', models.BooleanField(db_index=True, default=True)),
                ('device_fingerprint', models.CharField(blank=True, default='', max_length=120)),
                ('last_seen_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('assigned_cashier', models.ForeignKey(blank=True, help_text='Optional default or locked cashier for this counter', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='assigned_pos_terminals', to=settings.AUTH_USER_MODEL)),
                ('store', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='pos_terminals', to='warehouse.store')),
            ],
            options={
                'db_table': 'orders_posterminal',
                'ordering': ['terminal_id', 'id'],
            },
        ),
        migrations.AddIndex(
            model_name='posterminal',
            index=models.Index(fields=['store', 'is_active'], name='posterm_store_active_idx'),
        ),
        migrations.AddConstraint(
            model_name='posterminal',
            constraint=models.UniqueConstraint(fields=('store', 'terminal_id'), name='uniq_store_terminal_id'),
        ),
        migrations.AddConstraint(
            model_name='posterminal',
            constraint=models.UniqueConstraint(fields=('store', 'name'), name='uniq_store_terminal_name'),
        ),
    ]
