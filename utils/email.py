from django.db import transaction
from django.template.loader import render_to_string


def send_templated_email(
    *, subject: str, template_name: str, context: dict, to: list[str], dedupe_key: str | None = None
) -> None:
    """
    Render a plain-text email template and send it via the `send_email` background task.

    The task is queued only after the surrounding transaction commits, so emails are never
    sent for data that was rolled back. Without Celery the task runs inline (eager mode).
    """
    from apps.core.tasks import send_email

    recipients = [address for address in to if address]
    if not recipients:
        return
    body = render_to_string(template_name, context)
    transaction.on_commit(
        lambda: send_email.delay(
            subject=subject, message=body, recipient_list=recipients, dedupe_key=dedupe_key
        )
    )
