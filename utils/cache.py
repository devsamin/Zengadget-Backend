"""
Redis caching helpers: the cache-aside pattern with version-based invalidation.

Cache-aside (lazy loading):
    1. look in Redis                      -> HIT: return it (no database round trip)
    2. MISS: build the value from PostgreSQL
    3. store it in Redis with a TTL, return it

Invalidation by version ("namespaces"):
    Every key embeds a namespace version, e.g. `catalog:v7:products:<hash>`. When an admin
    changes a product we do `INCR ver:catalog` (7 -> 8). All old keys become unreachable at
    once (they expire on their own via TTL), so we never have to find and delete
    thousands of product-list keys one by one.

Rules followed here:
    * Bump versions only AFTER the database transaction commits (`bump_after_commit`).
      Bumping earlier lets a concurrent request re-cache the old rows under the new version.
    * Redis is a performance layer, never the source of truth. If Redis is down we log it
      and serve straight from PostgreSQL (fail open) instead of returning errors.
    * Cache only public, non-personal data. Carts, orders and anything per-user are never
      cached here.
"""

import hashlib
import logging
from collections.abc import Callable
from typing import Any

from django.core.cache import cache
from django.db import transaction

logger = logging.getLogger(__name__)

# Namespaces (what a version bump invalidates).
CATALOG = "catalog"  # products, prices, categories, brands, ratings, discounts, flash sale
CONTENT = "content"  # banners, home sections, announcement, footer, store settings
DASHBOARD = "dashboard"  # admin KPIs (short TTL, bumped on every order change)

_VERSION_KEY = "ver:{}"


def get_version(namespace: str) -> int:
    key = _VERSION_KEY.format(namespace)
    try:
        version = cache.get(key)
        if version is None:
            cache.add(key, 1, timeout=None)  # add() is atomic: only the first caller sets it
            version = cache.get(key) or 1
        return int(version)
    except Exception:
        logger.warning("Cache unavailable while reading version of %s", namespace, exc_info=True)
        return 0


def bump(*namespaces: str) -> None:
    for namespace in namespaces:
        key = _VERSION_KEY.format(namespace)
        try:
            try:
                cache.incr(key)
            except ValueError:  # key missing (first write, or Redis was flushed)
                cache.set(key, 2, timeout=None)
        except Exception:
            logger.warning("Cache unavailable while bumping %s", namespace, exc_info=True)
    if CATALOG in namespaces or CONTENT in namespaces:
        _schedule_warmup()


def _schedule_warmup() -> None:
    """Rebuild hot storefront caches in the background (debounced: one run per burst of edits)."""
    from django.conf import settings

    if not settings.CELERY_ENABLED:
        return
    try:
        if cache.add("warmup:pending", 1, timeout=3):
            from apps.content.tasks import warm_storefront_cache

            warm_storefront_cache.apply_async(countdown=2)
    except Exception:
        logger.warning("Could not schedule cache warm-up", exc_info=True)


def bump_after_commit(*namespaces: str) -> None:
    """Invalidate once the surrounding transaction commits (immediately when not in one)."""
    transaction.on_commit(lambda: bump(*namespaces))


def make_key(namespaces: tuple[str, ...], *parts: Any) -> str:
    versions = ".".join(f"{ns}{get_version(ns)}" for ns in namespaces)
    return ":".join([versions, *(str(p) for p in parts)])


def hash_params(params: dict) -> str:
    """Stable short hash for query parameters (order-independent)."""
    canonical = "&".join(f"{k}={v}" for k, v in sorted(params.items()) if v not in ("", None))
    return hashlib.sha1(canonical.encode(), usedforsecurity=False).hexdigest()[:16]


def cached_response(key: str, producer: Callable[[], Any], timeout: int):
    """Return a DRF Response served from Redis when possible, with an `X-Cache` header."""
    from rest_framework.response import Response

    data, hit = get_or_set(key, producer, timeout)
    response = Response(data)
    response["X-Cache"] = "HIT" if hit else "MISS"
    return response


def get_or_set(key: str, producer: Callable[[], Any], timeout: int) -> tuple[Any, bool]:
    """Cache-aside read. Returns (value, was_hit)."""
    try:
        value = cache.get(key)
    except Exception:
        logger.warning("Cache read failed for %s; serving from the database", key, exc_info=True)
        return producer(), False
    if value is not None:
        return value, True
    value = producer()
    if timeout > 0:
        try:
            cache.set(key, value, timeout=timeout)
        except Exception:
            logger.warning("Cache write failed for %s", key, exc_info=True)
    return value, False
