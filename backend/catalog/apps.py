from django.apps import AppConfig


class CatalogConfig(AppConfig):
    name = 'catalog'

    def ready(self):
        try:
            import catalog.signals  # noqa
        except ImportError:
            pass
