import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from utils.locks import single_instance

from .models import ONLINE_METHODS, Order, OrderStatus

logger = logging.getLogger(__name__)


@shared_task
@single_instance("cancel-unpaid-online-orders")
def cancel_unpaid_online_orders() -> int:
    """
    Celery beat, every 10 minutes: an online-payment order (bKash/Nagad/card) that is still
    unpaid after PAYMENT_PENDING_EXPIRY_MINUTES is cancelled and its stock released, so
    abandoned payments do not hold stock forever.

    Before cancelling we ask SSLCommerz once more (the IPN may simply be late). If the gateway
    cannot be reached we leave the order alone and try again next run.
    """
    from apps.payments.services import refresh_order_payment

    cutoff = timezone.now() - timedelta(minutes=settings.PAYMENT_PENDING_EXPIRY_MINUTES)
    numbers = list(
        Order.objects.filter(
            payment_method__in=ONLINE_METHODS, paid=False, status=OrderStatus.PENDING, created_at__lt=cutoff
        ).values_list("number", flat=True)[:100]
    )
    cancelled = 0
    for number in numbers:
        try:
            if refresh_order_payment(number):  # turned out to be paid
                continue
        except Exception:
            logger.warning("Could not reach the gateway for %s; will retry", number, exc_info=True)
            continue
        with transaction.atomic():
            # skip_locked: if an IPN is processing this order right now, leave it to that request.
            order = (
                Order.objects.select_for_update(skip_locked=True)
                .filter(number=number, paid=False, status=OrderStatus.PENDING)
                .first()
            )
            if order is None:
                continue
            from apps.payments.services import expire_open_payments

            from .services import set_status

            expire_open_payments(order)
            set_status(order=order, status=OrderStatus.CANCELLED, note="Payment was not completed in time")
            cancelled += 1
    return cancelled
