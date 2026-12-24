"""
Read-side queries for the catalogue ("selectors"). Views never build ORM queries themselves;
they call these functions, which keeps query optimisation (select_related, prefetch, caching)
in one place.
"""

from datetime import datetime

from django.conf import settings
from django.db.models import Case, F, Prefetch, Q, QuerySet, Value, When
from django.db.models import IntegerField as IntField
from django.utils import timezone

from utils import cache as zcache

from .models import Brand, Category, Product, ProductVariant
from .pricing import with_pricing

SORTS = {
    "popular": ["-sold", "-id"],
    "newest": ["-created_at", "-id"],
    "price-asc": ["price", "id"],
    "price-desc": ["-price", "id"],
    "rating": ["-rating", "-review_count", "-id"],
}


# ---------------------------------------------------------------------------
# Category tree (tiny, read on every catalogue request -> cached in Redis)
# ---------------------------------------------------------------------------
def _build_catalog_meta() -> dict:
    from apps.marketing.models import FlashSale

    categories = list(Category.objects.values("id", "name", "slug", "parent_id", "visible", "position"))
    flash = FlashSale.objects.filter(pk=1).values("active", "ends_at").first() or {}
    ends_at = flash.get("ends_at")
    return {
        "categories": categories,
        "flash_ends_at": ends_at.isoformat() if flash.get("active") and ends_at else None,
    }


def catalog_meta() -> dict:
    key = zcache.make_key((zcache.CATALOG,), "meta")
    value, _ = zcache.get_or_set(key, _build_catalog_meta, settings.CACHE_TTL_CATALOG)
    return value


def catalog_ttl(default: int) -> int:
    """
    Cap a cache lifetime at the moment the flash sale ends: after that instant prices change,
    so a cached product list must not outlive it.
    """
    ends_at = catalog_meta()["flash_ends_at"]
    if not ends_at:
        return default
    remaining = int((datetime.fromisoformat(ends_at) - timezone.now()).total_seconds())
    return max(1, min(default, remaining)) if remaining > 0 else default


def category_family(category_id: int, categories: list[dict] | None = None) -> list[int]:
    """The category and all its descendants (frontend `categoryFamily`)."""
    categories = categories if categories is not None else catalog_meta()["categories"]
    children: dict[int | None, list[int]] = {}
    for c in categories:
        children.setdefault(c["parent_id"], []).append(c["id"])
    result, stack = [], [category_id]
    while stack:
        current = stack.pop()
        result.append(current)
        stack.extend(children.get(current, []))
    return result


def visible_category_ids() -> set[int]:
    """Categories shoppers can see: visible themselves and every ancestor visible."""
    categories = catalog_meta()["categories"]
    hidden: set[int] = set()
    for c in categories:
        if not c["visible"]:
            hidden.update(category_family(c["id"], categories))
    return {c["id"] for c in categories} - hidden


def resolve_category_ids(values: list[str]) -> list[int]:
    """Accept ids or slugs (frontend URLs use slugs: /categories/audio)."""
    categories = catalog_meta()["categories"]
    by_slug = {c["slug"]: c["id"] for c in categories}
    ids = {c["id"] for c in categories}
    resolved = []
    for value in values:
        if value.isdigit() and int(value) in ids:
            resolved.append(int(value))
        elif value in by_slug:
            resolved.append(by_slug[value])
    return resolved


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------
def base_products(*, storefront: bool = True) -> QuerySet:
    qs = Product.objects.select_related("brand", "category").prefetch_related(
        Prefetch("variants", queryset=ProductVariant.objects.order_by("position", "id"))
    )
    if storefront:
        # Active products, in a visible category, from an active brand (frontend `storefrontProducts`).
        qs = qs.filter(
            status=Product.Status.ACTIVE, brand__active=True, category_id__in=visible_category_ids()
        )
    return with_pricing(qs)


# Long columns product cards never show. Skipping them keeps list/home queries small,
# which matters when every byte crosses to a remote database.
CARD_DEFERRED = (
    "description",
    "features",
    "specifications",
    "warranty",
    "cost_price",
    "low_stock_alerted_at",
)


def card_products(qs: QuerySet) -> QuerySet:
    return qs.defer(*CARD_DEFERRED)


def search_products(qs: QuerySet, search: str) -> QuerySet:
    """Every term must match name, brand, category or SKU; name matches rank higher."""
    terms = [t for t in search.lower().split() if t]
    if not terms:
        return qs
    for term in terms:
        qs = qs.filter(
            Q(name__icontains=term)
            | Q(brand__name__icontains=term)
            | Q(category__name__icontains=term)
            | Q(sku__icontains=term)
        )
    score = Value(1, output_field=IntField())
    for term in terms:
        score = score + Case(When(name__icontains=term, then=1), default=0, output_field=IntField())
    return qs.annotate(search_score=score)


def _truthy(value: str | None) -> bool:
    return (value or "").lower() in {"1", "true", "yes"}


def _csv(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def filter_products(params) -> QuerySet:
    """Storefront product list (frontend `queryProducts`)."""
    qs = base_products()
    if category_values := _csv(params.get("category")):
        family = set()
        for category_id in resolve_category_ids(category_values):
            family.update(category_family(category_id))
        qs = qs.filter(category_id__in=family)
    if brand_values := _csv(params.get("brand")):
        ids = [int(v) for v in brand_values if v.isdigit()]
        slugs = [v for v in brand_values if not v.isdigit()]
        qs = qs.filter(Q(brand_id__in=ids) | Q(brand__slug__in=slugs))
    if (min_price := params.get("minPrice", "")).isdigit():
        qs = qs.filter(price__gte=int(min_price))
    if (max_price := params.get("maxPrice", "")).isdigit():
        qs = qs.filter(price__lte=int(max_price))
    if _truthy(params.get("inStock")):
        qs = qs.filter(stock__gt=0)
    if _truthy(params.get("onSale")):
        qs = qs.filter(price__lt=F("regular_price"))
    if _truthy(params.get("flashSale")):
        qs = qs.filter(flash_price__isnull=False)
    for flag, field in (
        ("featured", "featured"),
        ("bestSeller", "best_seller"),
        ("newArrival", "new_arrival"),
    ):
        if _truthy(params.get(flag)):
            qs = qs.filter(**{field: True})

    search = (params.get("search") or "").strip()
    sort = params.get("sort") or ("relevance" if search else "popular")
    qs = search_products(qs, search)
    if sort == "relevance" and search:
        return qs.order_by("-search_score", "-sold", "-id")
    return qs.order_by(*SORTS.get(sort, SORTS["popular"]))


def related_products(product: Product, limit: int = 8) -> QuerySet:
    return (
        card_products(base_products())
        .filter(category_id__in=category_family(product.category.parent_id or product.category_id))
        .exclude(pk=product.pk)
        .order_by("-sold", "-id")[:limit]
    )


def storefront_brands() -> QuerySet:
    return Brand.objects.filter(active=True).order_by("name")
