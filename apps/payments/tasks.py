import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from utils.locks import single_instance

from .models import Payment
from .services import refresh_order_payment

logger = logging.getLogger(__name__)


@shared_task
@single_instance("reconcile-pending-payments")
def reconcile_pending_payments() -> int:
    """
    Celery beat, every 15 minutes: the safety net for lost IPNs. For payments still
    "initiated" after 5 minutes, ask SSLCommerz directly whether the money arrived.
    """
    now = timezone.now()
    numbers = set(
        Payment.objects.filter(
            status=Payment.Status.INITIATED,
            created_at__lt=now - timedelta(minutes=5),
            created_at__gt=now - timedelta(days=2),
        ).values_list("order__number", flat=True)[:100]
    )
    fixed = 0
    for number in numbers:
        try:
            if refresh_order_payment(number):
                fixed += 1
        except Exception:
            logger.warning("Reconciliation failed for %s", number, exc_info=True)
    return fixed
