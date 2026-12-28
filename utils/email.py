import logging
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.template import TemplateDoesNotExist
from django.template.loader import get_template, render_to_string

logger = logging.getLogger(__name__)

# Where the HTML layout expects the built-in logo; `send_email` attaches the picture under this id.
LOGO_CID = "logo"


def _is_social_page(url) -> bool:
    """A bare "https://facebook.com" is an unfilled setting, not the store's page."""
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and bool(parts.hostname and parts.path.strip("/"))
    except (AttributeError, TypeError, ValueError):  # e.g. "https://[broken"
        return False


def _brand() -> dict:
    """Store details for the header and footer of every HTML email, from the admin settings."""
    from apps.content.models import StoreSettings

    store = StoreSettings.load()
    uploaded = store.logo if store.logo.startswith("https://") else ""
    return {
        "name": store.store_name,
        "tagline": store.tagline,
        "email": store.email,
        "phone": store.phone,
        "address": store.address,
        "uploaded_logo": uploaded,
        "logo_src": uploaded or f"cid:{LOGO_CID}",
        "url": settings.FRONTEND_URL,
        "social": [
            (name.capitalize(), url) for name, url in (store.social or {}).items() if _is_social_page(url)
        ],
    }


def _render_html(template_name: str, context: dict) -> str | None:
    """
    None when there is no HTML version. Emails are rendered inside checkout, sign-up and password
    reset, so a problem with the branding only costs the design: the text version is still sent.
    """
    try:
        template = get_template(template_name)
    except TemplateDoesNotExist:
        return None
    try:
        return template.render({**context, "brand": _brand()})
    except Exception:
        logger.exception("Could not render %s; sending the text version only", template_name)
        return None


def send_templated_email(
    *, subject: str, template_name: str, context: dict, to: list[str], dedupe_key: str | None = None
) -> None:
    """
    Render an email template and send it via the `send_email` background task.

    `template_name` is the plain-text version ("x.txt"). When "x.html" exists next to it, the
    email also carries that branded version; mail apps show it and fall back to the text.

    The task is queued only after the surrounding transaction commits, so emails are never
    sent for data that was rolled back. Without Celery the task runs inline (eager mode).
    """
    from apps.core.tasks import send_email

    recipients = [address for address in to if address]
    if not recipients:
        return
    body = render_to_string(template_name, context)
    html = _render_html(f"{template_name.removesuffix('.txt')}.html", context)
    transaction.on_commit(
        lambda: send_email.delay(
            subject=subject, message=body, html_message=html, recipient_list=recipients, dedupe_key=dedupe_key
        )
    )
