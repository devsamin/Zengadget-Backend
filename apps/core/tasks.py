import logging

from celery import shared_task
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def send_email(self, *, subject: str, message: str, recipient_list: list[str]) -> None:
    """
    Send a plain-text email, retrying transient failures when running on a worker.

    Failures are logged here without the task arguments: email bodies may contain one-time
    passwords, and Celery's own failure log would include them verbatim.
    """
    try:
        send_mail(subject, message, None, recipient_list, fail_silently=False)
    except Exception as exc:
        # Inline (eager) execution must not block or fail the HTTP request with retries.
        if self.request.is_eager or self.request.retries >= self.max_retries:
            logger.error(
                "Failed to send email %r after %d attempt(s): %s",
                subject,
                self.request.retries + 1,
                exc.__class__.__name__,
            )
            return
        raise self.retry(exc=exc, countdown=self.default_retry_delay * 2**self.request.retries) from None
