import logging
from email.mime.image import MIMEImage
from functools import cache as memoize
from pathlib import Path

from celery import shared_task
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives

from utils.email import LOGO_CID

logger = logging.getLogger(__name__)

# How long we remember that an email with a given dedupe key was sent.
DEDUPE_TTL = 7 * 24 * 60 * 60

LOGO_FILE = Path(__file__).parent / "assets" / "email-logo.png"


@memoize
def _logo_bytes() -> bytes:
    return LOGO_FILE.read_bytes()


def _build(subject: str, message: str, recipients: list[str], html: str | None) -> EmailMultiAlternatives:
    email = EmailMultiAlternatives(subject, message, None, recipients)
    if html:
        email.attach_alternative(html, "text/html")
        if f"cid:{LOGO_CID}" in html:
            # The logo travels inside the email, so it shows without "load remote images".
            logo = MIMEImage(_logo_bytes(), "png")
            logo.add_header("Content-ID", f"<{LOGO_CID}>")
            logo.add_header("Content-Disposition", "inline", filename="logo.png")
            email.mixed_subtype = "related"
            email.attach(logo)
    return email


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def send_email(
    self,
    *,
    subject: str,
    message: str,
    recipient_list: list[str],
    html_message: str | None = None,
    dedupe_key: str | None = None,
) -> None:
    """
    Send an email (plain text, plus HTML when given), retrying transient failures when running on a worker.

    Idempotency: with `acks_late` a task can run twice (worker crash, broker redelivery). When a
    `dedupe_key` is given (e.g. "order-placed:ZG-10501") we claim it atomically in Redis with
    `cache.add` first; a second run finds the key and skips, so customers never get the same
    email twice. The claim is released if sending fails so a retry can try again.

    Failures are logged without the task arguments: email bodies may contain one-time
    passwords, and Celery's own failure log would include them verbatim.
    """
    claim = f"email-sent:{dedupe_key}" if dedupe_key else None
    if claim and not cache.add(claim, 1, timeout=DEDUPE_TTL):
        logger.info("Skipping duplicate email %s", dedupe_key)
        return
    try:
        _build(subject, message, recipient_list, html_message).send(fail_silently=False)
    except Exception as exc:
        if claim:
            cache.delete(claim)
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
