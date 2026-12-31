from django.db import migrations, models
import saas.models


class Migration(migrations.Migration):

    dependencies = [
        ('saas', '0008_alter_platformwebsiteconfig_hero_subtitle_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='platformwebsiteconfig',
            name='onboarding_config',
            field=models.JSONField(blank=True, default=saas.models.default_onboarding_config),
        ),
        migrations.AddField(
            model_name='platformwebsiteconfig',
            name='setup_guide_url',
            field=models.CharField(blank=True, default='', max_length=320),
        ),
    ]
