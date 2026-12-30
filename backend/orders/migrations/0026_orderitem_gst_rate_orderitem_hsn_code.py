# Generated manually for OrderItem GST/HSN sale-time snapshot freeze

from decimal import Decimal
from django.db import migrations, models


def backfill_orderitem_gst_hsn(apps, schema_editor):
    OrderItem = apps.get_model('orders', 'OrderItem')
    qs = OrderItem.objects.filter(
        models.Q(gst_rate__isnull=True) | models.Q(hsn_code='')
    ).select_related('product', 'product__parent_product', 'pos_item')
    to_update = []
    for item in qs.iterator(chunk_size=500):
        changed = False
        prod = item.product
        parent = getattr(prod, 'parent_product', None) if prod else None
        pos_it = item.pos_item
        if item.gst_rate is None:
            raw_gst = None
            if prod and getattr(prod, 'gst_rate', None) is not None:
                raw_gst = prod.gst_rate
            elif parent and getattr(parent, 'gst_rate', None) is not None:
                raw_gst = parent.gst_rate
            elif pos_it and getattr(pos_it, 'gst_rate', None) is not None:
                raw_gst = pos_it.gst_rate
            if raw_gst is not None:
                item.gst_rate = Decimal(str(raw_gst)).quantize(Decimal('0.01'))
                changed = True
        if not (item.hsn_code or '').strip():
            hsn = (
                (getattr(prod, 'hsn_code', None) or '').strip()
                or (getattr(parent, 'hsn_code', None) or '').strip()
                or (getattr(pos_it, 'hsn_code', None) or '').strip()
            )[:20]
            if hsn:
                item.hsn_code = hsn
                changed = True
        if changed:
            to_update.append(item)
            if len(to_update) >= 500:
                OrderItem.objects.bulk_update(to_update, ['gst_rate', 'hsn_code'])
                to_update.clear()
    if to_update:
        OrderItem.objects.bulk_update(to_update, ['gst_rate', 'hsn_code'])


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0025_order_client_bill_id_order_synced_from_offline_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='orderitem',
            name='gst_rate',
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text='GST % frozen at time of sale so future slab changes never alter historical invoices.',
                max_digits=5,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='hsn_code',
            field=models.CharField(
                blank=True,
                default='',
                help_text='HSN code frozen at time of sale.',
                max_length=20,
            ),
        ),
        migrations.RunPython(backfill_orderitem_gst_hsn, migrations.RunPython.noop),
    ]
