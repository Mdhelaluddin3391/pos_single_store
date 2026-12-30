import os
import logging
from celery import Celery

logger = logging.getLogger(__name__)

# Set default Django settings module for 'celery' program
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'exidash_backend.settings')

app = Celery('exidash_backend')

# Using a string here means the worker doesn't have to serialize the configuration object
app.config_from_object('django.conf:settings', namespace='CELERY')

# Load task modules from all registered Django apps
app.autodiscover_tasks()

from celery.signals import task_prerun, task_postrun


@task_prerun.connect
def _celery_task_prerun(**kwargs):
    """Ensure fresh DB connections and prevent DEBUG query-log memory buildup."""
    from django.db import close_old_connections, reset_queries
    close_old_connections()
    reset_queries()


@task_postrun.connect
def _celery_task_postrun(**kwargs):
    """Clear any accumulated SQL query logs and stale connections after each task."""
    from django.db import close_old_connections, reset_queries
    reset_queries()
    close_old_connections()

