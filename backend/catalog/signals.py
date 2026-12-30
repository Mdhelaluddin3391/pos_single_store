import logging
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from django.core.cache import cache
from .models import Category, Banner, Collection, Product, StoreProduct

logger = logging.getLogger(__name__)

def _clear_catalog_caches():
    """Clears all cached catalog and home-feed keys in Redis safely without relying on delete_pattern."""
    try:
        from warehouse.models import Store
        keys_to_clear = [
            "catalog_categories_v2",
            "catalog_categories_v2_staff",
            "catalog_banners_all",
            "catalog_banners_global",
            "catalog_banners_none",
            "catalog_banners_staff_all",
            "catalog_collections_all",
            "catalog_collections_staff_all",
            "catalog_collections_none",
            "storefront_home_feed_default",
            "storefront_home_feed_none",
        ]
        for sid in Store.objects.values_list('id', flat=True):
            keys_to_clear.extend([
                f"storefront_home_feed_{sid}",
                f"catalog_banners_{sid}",
                f"catalog_collections_{sid}",
                f"recommended_prods_{sid}",
            ])

        if hasattr(cache, 'delete_many'):
            cache.delete_many(keys_to_clear)
        else:
            for k in keys_to_clear:
                cache.delete(k)
    except Exception as e:
        logger.warning(f"Error clearing catalog caches: {e}")

@receiver([post_save, post_delete], sender=Category)
def category_cache_invalidation(sender, **kwargs):
    _clear_catalog_caches()

@receiver([post_save, post_delete], sender=Banner)
def banner_cache_invalidation(sender, **kwargs):
    _clear_catalog_caches()

@receiver([post_save, post_delete], sender=Collection)
def collection_cache_invalidation(sender, **kwargs):
    _clear_catalog_caches()

@receiver([post_save, post_delete], sender=Product)
def product_cache_invalidation(sender, instance, **kwargs):
    """Clear category and home-feed caches when a product changes."""
    _clear_catalog_caches()

@receiver([post_save, post_delete], sender=StoreProduct)
def store_product_cache_invalidation(sender, instance, **kwargs):
    """Clear store-specific caches when pricing/availability changes."""
    store_id = getattr(instance, 'store_id', None)
    if store_id:
        try:
            cache.delete_many([
                f'storefront_home_feed_{store_id}',
                f'catalog_banners_{store_id}',
                f'catalog_collections_{store_id}',
                f'recommended_prods_{store_id}',
                'storefront_home_feed_staff_default',
            ])
        except Exception as e:
            logger.warning(f"Error clearing per-store caches for store {store_id}: {e}")
    else:
        _clear_catalog_caches()

