from decimal import Decimal
from django.db import migrations


def seed_default_milestones(apps, schema_editor):
    PosLoyaltyMilestone = apps.get_model('orders', 'PosLoyaltyMilestone')
    if PosLoyaltyMilestone.objects.exists():
        return
    defaults = [
        {
            'name': 'Starter ₹500 Milestone',
            'spend_threshold': Decimal('500.00'),
            'profit_pool_share_pct': Decimal('40.00'),
            'max_discount_cap': None,
            'is_active': True,
        },
        {
            'name': 'Silver ₹1,000 Milestone',
            'spend_threshold': Decimal('1000.00'),
            'profit_pool_share_pct': Decimal('55.00'),
            'max_discount_cap': None,
            'is_active': True,
        },
        {
            'name': 'Gold ₹2,000 Milestone',
            'spend_threshold': Decimal('2000.00'),
            'profit_pool_share_pct': Decimal('70.00'),
            'max_discount_cap': None,
            'is_active': True,
        },
        {
            'name': 'Platinum ₹5,000 Milestone',
            'spend_threshold': Decimal('5000.00'),
            'profit_pool_share_pct': Decimal('85.00'),
            'max_discount_cap': None,
            'is_active': True,
        },
        {
            'name': 'Diamond ₹10,000 VIP Milestone',
            'spend_threshold': Decimal('10000.00'),
            'profit_pool_share_pct': Decimal('100.00'),
            'max_discount_cap': None,
            'is_active': True,
        },
    ]
    for row in defaults:
        PosLoyaltyMilestone.objects.create(**row)


def unseed_default_milestones(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0016_order_loyalty_discount_amount_and_more'),
    ]

    operations = [
        migrations.RunPython(seed_default_milestones, unseed_default_milestones),
    ]
