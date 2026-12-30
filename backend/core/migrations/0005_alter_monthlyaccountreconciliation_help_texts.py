# Generated for English help text refinements on MonthlyAccountReconciliation

from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0004_monthlyaccountreconciliation_closing_pay_later_outstanding_and_more'),
    ]

    operations = [
        migrations.AlterField(
            model_name='monthlyaccountreconciliation',
            name='closing_pay_later_outstanding',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), help_text='Total pending customer credit at end of month', max_digits=14),
        ),
        migrations.AlterField(
            model_name='monthlyaccountreconciliation',
            name='inflow_new_pay_later_given',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), help_text='Total new customer credit granted this month', max_digits=14),
        ),
        migrations.AlterField(
            model_name='monthlyaccountreconciliation',
            name='net_profit_after_all_opex',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), help_text='Net profit after all operating expenses, rent, bills, salaries, petty expenses', max_digits=14),
        ),
        migrations.AlterField(
            model_name='monthlyaccountreconciliation',
            name='opening_pay_later_outstanding',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), help_text='Total pending customer credit at start of month', max_digits=14),
        ),
    ]

