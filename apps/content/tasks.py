import logging

from celery import shared_task
from django.conf import settings

from utils import cache as zcache
from utils.locks import single_instance

logger = logging.getLogger(__name__)


@shared_task
@single_instance("warm-storefront-cache", timeout=60)
def warm_storefront_cache() -> None:
    """
    Rebuild the most visited cached responses right after an admin change, so the next
    shopper gets a cache HIT instead of paying for the slow first (database) request.
    """
    from apps.catalog import selectors as catalog
    from apps.catalog.views import _brand_payload, _category_payload

    from .selectors import build_home, build_public_settings

    jobs = [
        (zcache.make_key((zcache.CATALOG, zcache.CONTENT), "home"), build_home, settings.CACHE_TTL_HOME),
        (zcache.make_key((zcache.CONTENT,), "settings"), build_public_settings, settings.CACHE_TTL_CATALOG),
        (zcache.make_key((zcache.CATALOG,), "categories"), _category_payload, settings.CACHE_TTL_CATALOG),
        (zcache.make_key((zcache.CATALOG,), "brands"), _brand_payload, settings.CACHE_TTL_CATALOG),
    ]
    for key, producer, ttl in jobs:
        try:
            zcache.get_or_set(key, producer, catalog.catalog_ttl(ttl))
        except Exception:
            logger.exception("Cache warm-up failed for %s", key)
