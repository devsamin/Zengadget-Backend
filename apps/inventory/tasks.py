import logging

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.catalog.models import Product
from apps.core import activity
from apps.core.notify import store_notify_emails
from utils.email import send_templated_email
from utils.locks import single_instance

logger = logging.getLogger(__name__)


@shared_task
def check_low_stock(product_ids: list[int]) -> int:
    """
    After an order or stock change: alert once per product when it drops to the threshold.

    `low_stock_alerted_at` makes this idempotent: the UPDATE ... WHERE alerted_at IS NULL only
    succeeds for the first run, so a retried task (or two orders at once) sends one alert.
    """
    threshold = settings.LOW_STOCK_THRESHOLD
    alerted = 0
    for product in Product.objects.filter(
        pk__in=product_ids, stock__lte=threshold, low_stock_alerted_at__isnull=True
    ):
        with transaction.atomic():
            claimed = Product.objects.filter(pk=product.pk, low_stock_alerted_at__isnull=True).update(
                low_stock_alerted_at=timezone.now()
            )
            if not claimed:
                continue
            state = "is out of stock" if product.stock == 0 else f"is running low ({product.stock} left)"
            activity.record("inventory", f"{product.name} {state}")
            send_templated_email(
                subject=f"Low stock: {product.name}",
                template_name="inventory/emails/low_stock_alert.txt",
                context={"product": product, "threshold": threshold},
                to=store_notify_emails(),
                dedupe_key=f"low-stock:{product.pk}:{timezone.localdate().isoformat()}",
            )
            alerted += 1
    return alerted


@shared_task
@single_instance("low-stock-digest")
def send_low_stock_digest() -> int:
    """Celery beat, every morning: one email listing everything at or below the threshold."""
    products = list(
        Product.objects.filter(status=Product.Status.ACTIVE, stock__lte=settings.LOW_STOCK_THRESHOLD)
        .order_by("stock", "name")
        .values("name", "sku", "stock")
    )
    if products:
        today = timezone.localdate()
        send_templated_email(
            subject=f"Low-stock digest: {len(products)} product(s)",
            template_name="inventory/emails/low_stock_digest.txt",
            context={"products": products, "date": today},
            to=store_notify_emails(),
            dedupe_key=f"low-stock-digest:{today.isoformat()}",
        )
    return len(products)
