import re
from django.db import migrations

def fix_swapped_records(apps, schema_editor):
    PosCustomer = apps.get_model('orders', 'PosCustomer')
    Order = apps.get_model('orders', 'Order')

    for customer in PosCustomer.objects.all():
        name = str(customer.name or '').strip()
        phone = str(customer.phone or '').strip()

        clean_name = re.sub(r'[\s\-\(\)\+]', '', name)
        name_is_phone = clean_name.isdigit() and len(clean_name) >= 7
        phone_has_letters = bool(re.search(r'[a-zA-Z\u0900-\u097F]', phone))

        if name_is_phone and phone_has_letters:
            customer.name = phone
            customer.phone = name
            customer.save()

    for order in Order.objects.filter(order_type='OFFLINE'):
        c_name = str(order.customer_name or '').strip()
        c_phone = str(order.customer_phone or '').strip()

        if c_name and c_phone:
            clean_name = re.sub(r'[\s\-\(\)\+]', '', c_name)
            name_is_phone = clean_name.isdigit() and len(clean_name) >= 7
            phone_has_letters = bool(re.search(r'[a-zA-Z\u0900-\u097F]', c_phone))

            if name_is_phone and phone_has_letters:
                order.customer_name = c_phone
                order.customer_phone = c_name
                order.save(update_fields=['customer_name', 'customer_phone'])

def reverse_noop(apps, schema_editor):
    pass

class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0002_initial'),
    ]

    operations = [
        migrations.RunPython(fix_swapped_records, reverse_noop),
    ]
