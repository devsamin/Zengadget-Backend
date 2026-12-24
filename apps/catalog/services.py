from django.conf import settings
from django.db import transaction
from django.utils.text import slugify

from apps.core import activity
from apps.inventory.services import log_form_change
from utils import cache as zcache
from utils.exceptions import Conflict

from .models import Brand, Category, Product, ProductVariant


def unique_slug(model, desired: str, *, exclude_pk=None) -> str:
    """'Sony WH-1000XM4' -> 'sony-wh-1000xm4', then -2, -3 ... if taken (frontend `uniqueSlug`)."""
    base = slugify(desired)[:200] or "item"
    taken = set(
        model.objects.filter(slug__startswith=base).exclude(pk=exclude_pk).values_list("slug", flat=True)
    )
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def _invalidate():
    zcache.bump_after_commit(zcache.CATALOG, zcache.CONTENT)


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------
@transaction.atomic
def save_product(*, instance: Product | None, data: dict, actor=None) -> Product:
    variants_data = data.pop("variants", None)
    created = instance is None
    product = Product.objects.select_for_update().get(pk=instance.pk) if instance else Product()
    stock_before = 0 if created else product.stock

    for field, value in data.items():
        setattr(product, field, value)
    product.slug = unique_slug(
        Product, data.get("slug") or product.slug or product.name, exclude_pk=product.pk
    )
    product.save()

    if variants_data is not None:
        keep_ids = []
        for position, item in enumerate(variants_data):
            variant_id = item.get("id")
            variant = product.variants.filter(pk=variant_id).first() if variant_id else None
            variant = variant or ProductVariant(product=product)
            variant.name = item["name"].strip()
            variant.price_delta = item.get("price_delta", 0)
            variant.stock = item.get("stock", 0)
            variant.position = position
            variant.save()
            keep_ids.append(variant.pk)
        product.variants.exclude(pk__in=keep_ids).delete()

    if product.variants.exists():  # with variants, product stock is always their sum
        product.stock = sum(product.variants.values_list("stock", flat=True))
    if product.stock > settings.LOW_STOCK_THRESHOLD:
        product.low_stock_alerted_at = None
    product.save(update_fields=["stock", "low_stock_alerted_at", "updated_at"])

    log_form_change(product=product, before=stock_before, actor=actor, created=created)
    activity.record("product", f"{product.name} was {'added' if created else 'updated'}")
    _invalidate()
    return product


@transaction.atomic
def delete_product(product: Product) -> None:
    from .tasks import delete_cloudinary_images

    images = list(product.images or [])
    name = product.name
    product.delete()  # reviews, variants, flash-sale entry cascade; order lines keep their snapshot
    activity.record("product", f"{name} was deleted")
    _invalidate()
    transaction.on_commit(lambda: delete_cloudinary_images.delay(images))


# ---------------------------------------------------------------------------
# Categories & brands
# ---------------------------------------------------------------------------
@transaction.atomic
def save_category(*, instance: Category | None, data: dict) -> Category:
    category = instance or Category()
    for field, value in data.items():
        setattr(category, field, value)
    category.slug = unique_slug(
        Category, data.get("slug") or category.slug or category.name, exclude_pk=category.pk
    )
    category.save()
    _invalidate()
    return category


@transaction.atomic
def delete_category(category: Category) -> None:
    used = category.products.count()
    if used:
        raise Conflict(f"Move or delete the {used} product(s) in this category first.")
    if category.children.exists():
        raise Conflict("Delete or move its sub-categories first.")
    category.delete()  # home sections and discount rules for it cascade
    _invalidate()


@transaction.atomic
def save_brand(*, instance: Brand | None, data: dict) -> Brand:
    brand = instance or Brand()
    for field, value in data.items():
        setattr(brand, field, value)
    brand.slug = unique_slug(Brand, data.get("slug") or brand.slug or brand.name, exclude_pk=brand.pk)
    brand.save()
    _invalidate()
    return brand


@transaction.atomic
def delete_brand(brand: Brand) -> None:
    used = brand.products.count()
    if used:
        raise Conflict(f"Reassign or delete the {used} product(s) from this brand first.")
    brand.delete()
    _invalidate()
