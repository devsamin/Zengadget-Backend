import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from utils.email import send_templated_email
from utils.locks import single_instance

from .models import Cart
from .services import view_cart

logger = logging.getLogger(__name__)


@shared_task
@single_instance("abandoned-cart-reminders")
def send_abandoned_cart_reminders() -> int:
    """
    Celery beat, hourly: email signed-in customers whose cart has been idle for
    ABANDONED_CART_AFTER_HOURS (but less than 7 days). One reminder per idle period: any cart
    change clears `reminder_sent_at` again.

    Idempotency: the conditional UPDATE "claims" the cart; a second worker running the same
    batch updates 0 rows and skips the email.
    """
    now = timezone.now()
    idle_since = now - timedelta(hours=settings.ABANDONED_CART_AFTER_HOURS)
    candidates = (
        Cart.objects.filter(
            user__isnull=False,
            user__is_active=True,
            reminder_sent_at__isnull=True,
            updated_at__lt=idle_since,
            updated_at__gt=now - timedelta(days=7),
            items__isnull=False,
        )
        .select_related("user")
        .distinct()[:200]
    )
    sent = 0
    for cart in candidates:
        claimed = Cart.objects.filter(pk=cart.pk, reminder_sent_at__isnull=True).update(reminder_sent_at=now)
        if not claimed:
            continue
        view = view_cart(cart)
        if not view.lines:
            continue
        send_templated_email(
            subject="You left something in your ZenGadget cart",
            template_name="cart/emails/abandoned_cart.txt",
            context={"user": cart.user, "view": view, "cart_url": f"{settings.FRONTEND_URL}/cart"},
            to=[cart.user.email],
            dedupe_key=f"abandoned:{cart.pk}:{cart.updated_at:%Y%m%d%H%M}",
        )
        sent += 1
    return sent


@shared_task
@single_instance("purge-stale-carts")
def purge_stale_carts() -> int:
    """Celery beat, daily: delete guest carts (and empty account carts) untouched for N days."""
    cutoff = timezone.now() - timedelta(days=settings.GUEST_CART_RETENTION_DAYS)
    deleted, _ = (
        Cart.objects.filter(updated_at__lt=cutoff)
        .filter(Q(user__isnull=True) | Q(items__isnull=True))
        .delete()
    )
    logger.info("Purged %d stale carts", deleted)
    return deleted
