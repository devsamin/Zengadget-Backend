import logging

from celery import shared_task
from django.core.management import call_command
from django.utils import timezone

from .models import OneTimePassword

logger = logging.getLogger(__name__)


@shared_task
def purge_expired_otps() -> int:
    """Delete codes that can no longer be used. Scheduled by Celery beat (see settings)."""
    deleted, _ = OneTimePassword.objects.filter(expires_at__lt=timezone.now()).delete()
    logger.info("Purged %d expired one-time passwords", deleted)
    return deleted


@shared_task
def flush_expired_tokens() -> None:
    """Remove expired refresh tokens from SimpleJWT's blacklist tables."""
    call_command("flushexpiredtokens")
