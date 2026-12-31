from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('saas', '0006_tenantpurgelog_trialclaim_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='subscriptionplan',
            name='max_counters',
            field=models.IntegerField(default=5),
        ),
    ]
