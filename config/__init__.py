# Load the Celery app when Django starts so @shared_task binds to it.
# Celery only talks to a broker when CELERY_ENABLED=true; otherwise tasks run eagerly in-process.
from .celery import app as celery_app

__all__ = ("celery_app",)
