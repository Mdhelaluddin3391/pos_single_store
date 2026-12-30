from django.core.management.base import BaseCommand
from core.models import ExpenseCategory

DEFAULT_CATEGORIES = [
    {
        'code': 'RENT',
        'name': 'Store Room / Godown Rent',
        'description': 'Dark store, shop, warehouse room lease and godown rent',
        'icon_name': 'Building2',
        'color_code': 'indigo',
        'is_system_default': True,
    },
    {
        'code': 'ELECTRICITY',
        'name': 'Electricity & Power Bill',
        'description': 'Grid power, heavy load chiller/freezer electricity bills, generator fuel',
        'icon_name': 'Zap',
        'color_code': 'amber',
        'is_system_default': True,
    },
    {
        'code': 'FLEET_VEHICLE',
        'name': 'Delivery Fleet & Vehicles',
        'description': 'Delivery vehicle EMIs, monthly rental, petrol/diesel, EV charging, servicing & insurance',
        'icon_name': 'Truck',
        'color_code': 'blue',
        'is_system_default': True,
    },
    {
        'code': 'STAFF_PAYROLL',
        'name': 'Staff Wages & Salaries',
        'description': 'Store keepers, pickers, packers, helpers, overtime pay',
        'icon_name': 'Users',
        'color_code': 'emerald',
        'is_system_default': True,
    },
    {
        'code': 'INBOUND_LOGISTICS',
        'name': 'Inbound Freight & Transport',
        'description': 'Vehicle transport, carrier freight, and restocking carriage inward',
        'icon_name': 'Package',
        'color_code': 'violet',
        'is_system_default': True,
    },
    {
        'code': 'PACKAGING',
        'name': 'Packaging Material & Bags',
        'description': 'Carry bags, cartons, corrugated boxes, tape, invoice rolls',
        'icon_name': 'ShoppingBag',
        'color_code': 'rose',
        'is_system_default': True,
    },
    {
        'code': 'STORE_MAINTENANCE',
        'name': 'Store & Chiller Maintenance',
        'description': 'Deep freezer/AC servicing, electrical repairs, pest control, shelving',
        'icon_name': 'Wrench',
        'color_code': 'slate',
        'is_system_default': True,
    },
    {
        'code': 'MISCELLANEOUS',
        'name': 'Miscellaneous Expenses',
        'description': 'Tea, drinking water, cleaning supplies, internet broadband, council dues',
        'icon_name': 'MoreHorizontal',
        'color_code': 'gray',
        'is_system_default': True,
    },
]

class Command(BaseCommand):
    help = 'Seeds standard default expense categories for ExiDash OpEx'

    def handle(self, *args, **options):
        created_count = 0
        for item in DEFAULT_CATEGORIES:
            cat, created = ExpenseCategory.objects.get_or_update(
                code=item['code'],
                defaults={
                    'name': item['name'],
                    'description': item['description'],
                    'icon_name': item['icon_name'],
                    'color_code': item['color_code'],
                    'is_system_default': True,
                    'is_active': True,
                }
            ) if hasattr(ExpenseCategory.objects, 'get_or_update') else ExpenseCategory.objects.update_or_create(
                code=item['code'],
                defaults={
                    'name': item['name'],
                    'description': item['description'],
                    'icon_name': item['icon_name'],
                    'color_code': item['color_code'],
                    'is_system_default': True,
                    'is_active': True,
                }
            )
            if created:
                created_count += 1
        self.stdout.write(self.style.SUCCESS(f"Successfully synced {len(DEFAULT_CATEGORIES)} expense categories (Created: {created_count})"))

