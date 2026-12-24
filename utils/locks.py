"""
Distributed locks in Redis, used to stop scheduled (Celery beat) jobs from overlapping.

Example problem: `cancel_unpaid_online_orders` runs every 10 minutes. If one run takes 11
minutes (slow database), the next run starts while the first is still going and both try to
cancel the same orders. `@single_instance` makes the second run skip.

How it works: `cache.add()` maps to Redis `SET key value NX EX ttl`, which is atomic: only
one caller can create the key. The TTL guarantees the lock disappears even if the worker
crashes before releasing it.
"""

import functools
import logging
import uuid

from django.core.cache import cache

logger = logging.getLogger(__name__)


def single_instance(lock_name: str, *, timeout: int = 15 * 60):
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            key = f"lock:{lock_name}"
            token = uuid.uuid4().hex
            if not cache.add(key, token, timeout=timeout):
                logger.info("Skipping %s: previous run still in progress", lock_name)
                return None
            try:
                return func(*args, **kwargs)
            finally:
                # Release only our own lock (it may have expired and been taken by another run).
                if cache.get(key) == token:
                    cache.delete(key)

        return wrapper

    return decorator
