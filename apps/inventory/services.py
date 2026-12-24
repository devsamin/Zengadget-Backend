"""
Stock changes. Every function here:

1. locks the product (and variant) rows with SELECT ... FOR UPDATE, so two transactions that
   touch the same product run one after the other instead of overwriting each other
   ("lost update" / overselling the last unit);
2. locks rows in a fixed order (by id) so two checkouts with the same items in a different
   order cannot deadlock;
3. writes an InventoryLog row in the same transaction;
4. invalidates the catalogue cache only after commit.
"""

from collections import defaultdict
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from rest_framework.exceptions import ValidationError

from apps.catalog.models import Product, ProductVariant
from apps.core import activity
from utils import cache as zcache

from .models import InventoryLog


class OutOfStock(ValidationError):
    default_code = "out_of_stock"


@dataclass(frozen=True)
class StockLine:
    product_id: int
    variant_id: int | None
    qty: int


def _lock(product_ids, variant_ids):
    products = {
        p.pk: p for p in Product.objects.select_for_update().filter(pk__in=product_ids).order_by("pk")
    }
    variants = {
        v.pk: v for v in ProductVariant.objects.select_for_update().filter(pk__in=variant_ids).order_by("pk")
    }
    return products, variants


def _recalculate(product: Product) -> None:
    variants = list(product.variants.all())
    if variants:
        product.stock = sum(v.stock for v in variants)


def _schedule_low_stock_check(product_ids) -> None:
    from .tasks import check_low_stock

    ids = sorted(set(product_ids))
    transaction.on_commit(lambda: check_low_stock.delay(ids))


@transaction.atomic
def move_stock(lines: list[StockLine], *, direction: int, reason: str, actor=None) -> None:
    """
    direction=-1 reserves stock for an order (and counts it as sold);
    direction=+1 puts it back (cancel / return). Raises OutOfStock before changing anything.
    """
    product_ids = sorted({line.product_id for line in lines})
    variant_ids = sorted({line.variant_id for line in lines if line.variant_id})
    products, variants = _lock(product_ids, variant_ids)

    needed: dict[tuple[int, int | None], int] = defaultdict(int)
    for line in lines:
        needed[(line.product_id, line.variant_id)] += line.qty

    if direction < 0:
        for (product_id, variant_id), qty in needed.items():
            product = products.get(product_id)
            if product is None:
                raise OutOfStock({"items": ["A product in your cart is no longer available."]})
            available = variants[variant_id].stock if variant_id else product.stock
            if qty > available:
                message = (
                    f"Only {available} of {product.name} left."
                    if available
                    else f"{product.name} just sold out."
                )
                raise OutOfStock({"items": [message]})

    logs = []
    for (product_id, variant_id), qty in needed.items():
        product = products.get(product_id)
        if product is None:  # product deleted since the order was placed: nothing to restock
            continue
        change = direction * qty
        if variant_id and variant_id in variants:
            variant = variants[variant_id]
            variant.stock = max(0, variant.stock + change)
            variant.save(update_fields=["stock"])
            _recalculate(product)
        else:
            product.stock = max(0, product.stock + change)
        product.sold = max(0, product.sold - change)
        product.save(update_fields=["stock", "sold", "updated_at"])
        logs.append(
            InventoryLog(
                product=product,
                variant_id=variant_id if variant_id in variants else None,
                change=change,
                stock_after=product.stock,
                reason=reason,
                actor=actor,
            )
        )
    InventoryLog.objects.bulk_create(logs)
    zcache.bump_after_commit(zcache.CATALOG)
    if direction < 0:
        _schedule_low_stock_check(product_ids)


@transaction.atomic
def adjust_stock(
    *, product_id: int, variant_id: int | None, new_stock: int, reason: str, actor=None
) -> Product:
    """Admin sets an absolute stock level (stock count, restock, write-off)."""
    products, variants = _lock([product_id], [variant_id] if variant_id else [])
    product = products.get(product_id)
    if product is None:
        raise ValidationError({"product_id": ["Product not found."]})
    if variant_id:
        variant = variants.get(variant_id)
        if variant is None or variant.product_id != product.pk:
            raise ValidationError({"variant_id": ["This variant does not belong to the product."]})
        before = variant.stock
        variant.stock = new_stock
        variant.save(update_fields=["stock"])
        _recalculate(product)
    else:
        if product.variants.exists():
            raise ValidationError({"variant_id": ["Choose which variant to adjust."]})
        before = product.stock
        product.stock = new_stock
    if product.stock > settings.LOW_STOCK_THRESHOLD:
        product.low_stock_alerted_at = None  # re-arm the low-stock alert after a restock
    product.save(update_fields=["stock", "low_stock_alerted_at", "updated_at"])
    InventoryLog.objects.create(
        product=product,
        variant_id=variant_id,
        change=new_stock - before,
        stock_after=product.stock,
        reason=reason,
        actor=actor,
    )
    activity.record("inventory", f"Stock updated for {product.name} ({product.stock} on hand)")
    zcache.bump_after_commit(zcache.CATALOG, zcache.DASHBOARD)
    _schedule_low_stock_check([product.pk])
    return product


def log_form_change(*, product: Product, before: int, actor=None, created: bool) -> None:
    """Product form saved with a different stock number (frontend: 'Edited in product form')."""
    change = product.stock - before
    if change:
        InventoryLog.objects.create(
            product=product,
            change=change,
            stock_after=product.stock,
            reason="Opening stock" if created else "Edited in product form",
            actor=actor,
        )
