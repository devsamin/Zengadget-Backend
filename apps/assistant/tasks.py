import logging

from celery import shared_task
from django.conf import settings

from utils.locks import single_instance

from . import knowledge

logger = logging.getLogger(__name__)


@shared_task
@single_instance("sync-knowledge")
def sync_knowledge() -> dict | None:
    """Celery beat, every 30 minutes: re-index products, policies and FAQ that changed."""
    if not settings.ASSISTANT_ENABLED:
        return None
    result = knowledge.sync()
    if result["updated"] or result["removed"]:
        logger.info("Assistant knowledge updated: %s", result)
    return result
