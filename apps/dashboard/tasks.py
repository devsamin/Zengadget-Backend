from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from apps.core.notify import store_notify_emails
from utils.email import send_templated_email
from utils.locks import single_instance

from . import analytics as a


@shared_task
@single_instance("daily-sales-report")
def send_daily_sales_report() -> dict:
    """Celery beat, 08:00 Dhaka time: yesterday's numbers to the owner/managers."""
    yesterday = timezone.localdate() - timedelta(days=1)
    r = a.Range(yesterday, yesterday)
    summary = a.summarise(r)
    send_templated_email(
        subject=f"ZenGadget daily report for {yesterday:%d %b %Y}",
        template_name="dashboard/emails/daily_report.txt",
        context={
            "day": yesterday,
            "s": summary,
            "statuses": a.status_breakdown(r),
            "products": a.product_performance(r, limit=5),
        },
        to=store_notify_emails(),
        dedupe_key=f"daily-report:{yesterday.isoformat()}",
    )
    return summary
