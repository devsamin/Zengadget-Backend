import logging

from celery import shared_task
from django.core.cache import cache
from django.utils import timezone

from apps.core import activity
from utils import cache as zcache
from utils.locks import single_instance

from .models import Coupon, FlashSale

logger = logging.getLogger(__name__)


@shared_task
@single_instance("deactivate-expired-coupons")
def deactivate_expired_coupons() -> int:
    """Celery beat, daily 00:05 Dhaka time: switch off coupons whose last valid day has passed."""
    today = timezone.localdate()
    count = Coupon.objects.filter(active=True, expires_at__lt=today).update(active=False)
    if count:
        activity.record("marketing", f"{count} expired coupon(s) were deactivated")
    return count


@shared_task
def sync_flash_sale() -> bool:
    """
    Celery beat, every minute: when the flash sale starts/ends, prices change for many
    products at once. Detect the switch and invalidate the catalogue and home caches.
    (Cached lists also cap their TTL at the sale's end time; this is the safety net.)
    """
    sale = FlashSale.objects.filter(pk=1).only("active", "ends_at").first()
    live = bool(sale and sale.is_live)
    previous = cache.get("flash:live")
    if previous is not None and previous != live:
        zcache.bump(zcache.CATALOG, zcache.CONTENT)
        logger.info("Flash sale is now %s; catalogue cache invalidated", "live" if live else "over")
        if not live:
            activity.record("marketing", "Flash sale ended")
    cache.set("flash:live", live, timeout=None)
    return live
