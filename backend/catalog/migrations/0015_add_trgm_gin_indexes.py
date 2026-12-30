from django.db import migrations

class Migration(migrations.Migration):
    dependencies = [
        ('catalog', '0014_gs1masterproduct_field_sources_and_more'),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                "CREATE EXTENSION IF NOT EXISTS pg_trgm;",
                "CREATE INDEX IF NOT EXISTS idx_cat_prod_name_trgm ON catalog_product USING gin (name gin_trgm_ops);",
                "CREATE INDEX IF NOT EXISTS idx_cat_prod_kw_trgm ON catalog_product USING gin (search_keywords gin_trgm_ops);",
                "CREATE INDEX IF NOT EXISTS idx_cat_prod_desc_trgm ON catalog_product USING gin (description gin_trgm_ops);",
            ],
            reverse_sql=[
                "DROP INDEX IF EXISTS idx_cat_prod_name_trgm;",
                "DROP INDEX IF EXISTS idx_cat_prod_kw_trgm;",
                "DROP INDEX IF EXISTS idx_cat_prod_desc_trgm;",
            ]
        ),
    ]
